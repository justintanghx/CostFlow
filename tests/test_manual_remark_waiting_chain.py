from copy import deepcopy
from threading import Event
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt

from costflow.app.controllers.edit_history import PersonalEditHistory
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.pending_edit import pending_edit_request
from tests.test_cloud_view_authority import (
    _editable_recognized_project_envelope,
    _pending_leaf_edit_window,
    _wait_until,
)


def surface(window, qapp, tmp_path):
    runtime, scope, model, cell, _ = _pending_leaf_edit_window(window, qapp)
    details = deepcopy(runtime.details)
    for item in details:
        item["is_user_modified"] = True
    runtime.fresh = _editable_recognized_project_envelope(
        scope, details=details, revision="manual-r1", sequence=7
    )
    assert window._v2_request_authoritative_view(preserve_verified_surface=True)
    assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
    assert (
        window._v2_leaf_edit_contract(
            model.rows()[model.row_for_id("leaf-a")], "remark"
        )["automatic"]
        is False
    )
    original = []
    assert window._v2_submit_authoritative_cell_edit(
        "leaf-a", "remark", "", "old-unknown", commands_out=original
    )
    store = PendingHistoryStore(tmp_path)
    request = pending_edit_request(tuple(original))
    store.claim(("org", "acct"), request)
    runtime.get_edit_history = lambda **k: {"revision": 1, "undo": [], "redo": []}
    runtime.get_mutation_receipt = lambda *a, **k: {"state": "unknown", "results": ()}
    runtime.ensure_session_ready = lambda: SimpleNamespace(active=True)
    submit = runtime.submit_mutation
    runtime.submit_mutation = lambda command, **k: submit(command)
    history = PersonalEditHistory(window, store=store)
    window._v2_undo_stack = history
    history.refresh()
    assert _wait_until(qapp, lambda: history.worker is None)
    return runtime, scope, model, cell, history, store, request, details


def test_unknown_manual_remark_accepts_latest_and_preserves_network_fence(
    loaded_window, qapp, tmp_path
):
    w = loaded_window
    r, scope, m, cell, h, store, old, details = surface(w, qapp, tmp_path)
    assert m.setData(cell("leaf-a", "remark"), "first")
    assert m.flags(cell("leaf-a", "remark")) & Qt.ItemFlag.ItemIsEditable
    assert (
        not m.flags(cell("leaf-a", "recognized_cost_code")) & Qt.ItemFlag.ItemIsEditable
    )
    assert m.setData(cell("leaf-a", "remark"), "latest")
    assert r.mutations == [] and store.read_all(("org", "acct")) == (old,)
    records = store.drafts(("org", "acct"))
    assert (
        len(records) == 1
        and records[0]["commands"][0]["payload"]["new_value"] == "latest"
    )
    assert records[0]["context"]["manual_remark_binding"]["automatic"] is False
    assert "leaf_edit_binding" not in records[0]["context"]
    h.refresh()
    assert _wait_until(qapp, lambda: h.worker is None)
    assert r.mutations == [] and m.data(cell("leaf-a", "remark")) == "latest"


@pytest.mark.parametrize(
    "read_case",
    ["valid", "permission", "automatic", "source", "failure", "partial", "conflict"],
)
def test_confirmation_requires_post_confirmation_verified_read(
    loaded_window, qapp, tmp_path, read_case
):
    w = loaded_window
    r, scope, m, cell, h, store, old, details = surface(w, qapp, tmp_path)
    assert m.setData(cell("leaf-a", "remark"), "new")
    before_serial = w._v2_manual_remark_read_serial
    started = Event()
    release = Event()
    load = r.load_authoritative_snapshot
    fresh = deepcopy(details)
    fresh[0].update(row_revision=2, remark="old-unknown")
    if read_case == "automatic":
        fresh[0]["is_user_modified"] = False
    if read_case == "source":
        fresh[0]["record_key"] = "different-record"
        fresh[0]["record_id"] = 99
    r.fresh = _editable_recognized_project_envelope(
        scope, details=fresh, revision="manual-r2", sequence=8
    )

    def held(scope):
        started.set()
        assert release.wait(5)
        if read_case == "failure":
            raise TimeoutError("synthetic failed authoritative read")
        return load(scope)

    r.load_authoritative_snapshot = held
    r.get_mutation_receipt = lambda *a, **k: {
        "state": "committed",
        "results": (
            SimpleNamespace(
                revision="2", payload={}, content_hash="confirmed", event_sequence=8
            ),
        ),
    }
    try:
        h.refresh()
        assert _wait_until(qapp, lambda: started.is_set() and h.worker is None)
        assert r.mutations == []
        assert w._v2_cloud_mutation_queue[0]["command"].expected_revision == "2"
        assert (
            w._v2_cloud_mutation_queue[0]["context"]["manual_remark_read_boundary"]
            >= before_serial
        )
        if read_case == "valid":
            prior_proof = w.__dict__.get("_v2_manual_remark_verified_read")
            state = w._v2_cloud_authority_state
            # A local repaint of retained rows is not a new authoritative read.
            w._v2_on_authoritative_view_loaded(
                state.current_generation(scope),
                scope,
                w._v2_cloud_snapshot,
                local_repaint=True,
            )
            assert w.__dict__.get("_v2_manual_remark_verified_read") == prior_proof
            assert r.mutations == []
        complete_check = w._v2_snapshot_is_locally_complete
        if read_case == "partial":
            w._v2_snapshot_is_locally_complete = lambda snapshot: False
        if read_case == "conflict":
            failure = RuntimeError("synthetic concurrent revision conflict")
            failure.status_code, failure.current_revision = 409, "3"
            r.failure = failure
            w._v2_cloud_conflict_resolver = lambda *args: "cancel"
        if read_case == "permission":
            original_contract = w._v2_leaf_edit_contract
            w._v2_leaf_edit_contract = lambda row, field: (
                None
                if row and row.row_id == "leaf-a"
                else original_contract(row, field)
            )
        release.set()
        assert _wait_until(qapp, lambda: w._v2_cloud_loading_scope is None)
        if read_case == "valid":
            assert _wait_until(
                qapp,
                lambda: len(r.mutations) == 1 and w._v2_cloud_active_mutation is None,
            )
            assert r.mutations[0].payload["new_value"] == "new"
            assert (
                r.mutations[0].idempotency_key != old["commands"][0]["idempotency_key"]
            )
            assert r.mutations[0].expected_revision == "2"
            assert m.data(cell("leaf-a", "remark")) == "new"
        elif read_case == "conflict":
            assert _wait_until(
                qapp,
                lambda: len(r.mutations) == 1 and w._v2_cloud_active_mutation is None,
            )
            assert r.mutations[0].expected_revision == "2"
            saved = store.drafts(("org", "acct"))[0]
            assert (
                saved["status"] == "failed"
                and saved["commands"][0]["payload"]["new_value"] == "new"
            )
        else:
            assert r.mutations == []
            assert (
                store.drafts(("org", "acct"))[0]["commands"][0]["payload"]["new_value"]
                == "new"
            )
        if read_case in {"failure", "partial"}:
            r.load_authoritative_snapshot = load
            w._v2_snapshot_is_locally_complete = complete_check
            # No explicit refresh or direct retry callback: real QTimer must
            # obtain a new authoritative snapshot and release the new intent.
            timer = w._v2_manual_remark_retry_timer
            assert timer.isActive() and 1000 <= timer.interval() <= 30000
            assert _wait_until(
                qapp,
                lambda: len(r.mutations) == 1 and w._v2_cloud_active_mutation is None,
            )
            assert r.mutations[0].payload["new_value"] == "new"
            assert (
                r.mutations[0].idempotency_key != old["commands"][0]["idempotency_key"]
            )
    finally:
        release.set()


def test_restart_recovers_stable_manual_text_without_runtime_identity(
    loaded_window, qapp, tmp_path
):
    w = loaded_window
    r, scope, m, cell, h, store, old, details = surface(w, qapp, tmp_path)
    assert m.setData(cell("leaf-a", "remark"), "durable text")
    command = w._v2_cloud_mutation_queue[0]["command"]
    w._v2_cloud_mutation_queue = []
    w.__dict__.pop("_v2_manual_remark_verified_read", None)
    h.store = PendingHistoryStore(tmp_path)
    w._v2_update_cloud_grid_editability()
    w._v2_restore_waiting_edit_drafts()
    assert len(w._v2_cloud_mutation_queue) == 1, {
        "meta": w._v2_cloud_row_metadata.get("leaf-a"),
        "flags": str(m.flags(cell("leaf-a", "remark"))),
        "draft": store.drafts(("org", "acct")),
        "contract": w._v2_leaf_edit_contract(
            m.rows()[m.row_for_id("leaf-a")], "remark"
        ),
    }

    recovered = w._v2_cloud_mutation_queue[0]
    assert recovered["command"] == command
    assert recovered["context"]["leaf_edit_binding"] == w._v2_leaf_edit_binding()
    assert "manual_remark_read_boundary" not in recovered["context"]
    w._v2_restore_waiting_edit_drafts()
    assert len(w._v2_cloud_mutation_queue) == 1 and r.mutations == []
    assert store.read_all(("org", "acct")) == (old,)


def test_failed_local_draft_save_keeps_text_and_sends_nothing(
    loaded_window, qapp, tmp_path, monkeypatch
):
    w = loaded_window
    r, scope, m, cell, h, store, old, details = surface(w, qapp, tmp_path)

    def fail(*a, **k):
        raise OSError("synthetic durable write failure")

    monkeypatch.setattr(h.store, "save_draft", fail)
    assert m.setData(cell("leaf-a", "remark"), "unsaved text")
    assert not w.__dict__.get("_v2_cloud_mutation_queue")
    assert any(
        entry["context"]["proposed_value"] == "unsaved text"
        for entry in w._v2_cloud_unsaved_edits.values()
    )
    assert store.read_all(("org", "acct")) == (old,) and r.mutations == []


def test_old_read_and_transport_proofs_cannot_release_manual_intent(
    loaded_window, qapp, tmp_path
):
    w = loaded_window
    r, scope, m, cell, h, store, old, details = surface(w, qapp, tmp_path)
    assert m.setData(cell("leaf-a", "remark"), "new")
    entry = w._v2_cloud_mutation_queue[0]
    proof = w._v2_manual_remark_verified_read
    entry["context"]["manual_remark_read_boundary"] = proof[0]
    reads = []
    w._v2_request_authoritative_view = lambda **kw: reads.append(kw) or True
    assert not w._v2_manual_remark_ready(entry)
    assert len(reads) == 1 and r.mutations == []
    # Even a numerically newer read from another transport is not permission.
    w._v2_manual_remark_verified_read = (
        proof[0] + 1,
        proof[1],
        proof[2],
        "wrong-transport",
    )
    assert not w._v2_manual_remark_ready(entry)
    assert entry["command"].expected_revision == "1"


def test_retry_timer_replacement_and_backoff_are_bound_to_current_entry(loaded_window, qapp, tmp_path):
    w = loaded_window
    r, scope, m, cell, h, store, old, details = surface(w, qapp, tmp_path)
    assert m.setData(cell("leaf-a", "remark"), "first")
    first = w._v2_cloud_mutation_queue[0]
    w._v2_schedule_manual_remark_read_retry(first)
    timer = w._v2_manual_remark_retry_timer
    assert timer.interval() == 1000
    assert m.setData(cell("leaf-a", "remark"), "latest")
    latest = w._v2_cloud_mutation_queue[0]
    assert latest is not first
    w._v2_schedule_manual_remark_read_retry(latest)
    assert not timer.isActive()
    assert w._v2_manual_remark_retry_entry is latest
    timer = w._v2_manual_remark_retry_timer
    timer.stop()
    latest["context"]["manual_remark_retry_attempt"] = 100
    w._v2_schedule_manual_remark_read_retry(latest)
    assert w._v2_manual_remark_retry_timer.interval() == 30000
    # A stale timer after transport change cannot read or transmit.
    reads = []
    w._v2_request_authoritative_view = lambda **kw: reads.append(kw)
    w._v2_cloud_transport_epoch = int(w.__dict__.get("_v2_cloud_transport_epoch") or 0) + 1
    w._v2_manual_remark_retry_timer.timeout.emit()
    assert reads == [] and r.mutations == []
    assert store.read_all(("org", "acct")) == (old,)
    assert store.drafts(("org", "acct"))[0]["commands"][0]["payload"]["new_value"] == "latest"

