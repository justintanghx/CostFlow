"""Recovery must confirm a stored edit without replaying it or blocking all edits."""
from copy import deepcopy
from dataclasses import replace
from types import MethodType, SimpleNamespace

import pytest

from costflow.services.cloud_runtime import MutationCommand, MutationResult
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.pending_edit import pending_edit_request
from tests.test_personal_edit_history_ui import HistoryServer, _window


def test_committed_forward_request_is_confirmed_read_only_after_restart(qtbot, tmp_path):
    command = MutationCommand(
        operation="upsert", entity_type="project_profile", entity_id="synthetic-project",
        field_key="summary_cost_owner", expected_revision="1", revision_scope="row",
        payload={"field_key": "cost_owner", "new_value": "Synthetic owner"},
        idempotency_key="lost-ack-before-upgrade", client_mutation_id="lost-ack-before-upgrade",
    )
    request = pending_edit_request((command,))
    store = PendingHistoryStore(tmp_path)
    assert store.claim(("org", "alice"), request) == request
    server = HistoryServer()
    receipt_reads, writes = [], []

    def get_receipt(pending, *, expected_user_id=""):
        assert expected_user_id == "alice"
        receipt_reads.append(deepcopy(pending))
        return {"state": "committed", "results": (MutationResult(
            revision="2", content_hash="confirmed-synthetic", event_sequence=5,
            payload={"revision": 2}),)}

    def never_replay(*args, **kwargs):
        writes.append((args, kwargs))
        raise AssertionError("opening a pending edit must not resubmit an unknown business write")

    server.get_mutation_receipt = get_receipt
    server.submit_mutation = never_replay
    window, history = _window(qtbot, tmp_path, server)
    # The actual Qt startup refresh currently leaves the durable slot occupied,
    # so blocks_new_edits keeps producing the user's exact resolve-pending banner.
    qtbot.waitUntil(lambda: history.worker is None)
    assert not history.blocks_new_edits(), "a read-confirmed committed edit still blocks every new edit"
    assert history.pending is None
    assert store.read(("org", "alice")) is None
    assert receipt_reads == [request]
    assert writes == []


def test_unknown_forward_request_keeps_its_input_without_fencing_unrelated_rows(tmp_path):
    first = MutationCommand(operation="upsert", entity_type="project_profile", entity_id="project-a",
        field_key="summary_cost_owner", expected_revision="1", payload={"new_value": "First draft"},
        idempotency_key="unknown-a", client_mutation_id="unknown-a")
    unrelated = replace(first, entity_id="project-b", idempotency_key="independent-b", client_mutation_id="independent-b")
    same_row = replace(first, field_key="summary_project_manager", idempotency_key="same-row-c", client_mutation_id="same-row-c")
    a, b, c = (pending_edit_request((command,)) for command in (first, unrelated, same_row))
    store = PendingHistoryStore(tmp_path)
    assert store.claim(("org", "alice"), a) == a
    assert store.claim(("org", "alice"), b) == b
    assert store.claim(("org", "alice"), c) == c
    assert store.read_all(("org", "alice")) == (a, b, c)
    assert store.clear(("org", "alice"), b)
    assert store.read_all(("org", "alice")) == (a, c)
    assert store.read_all(("org", "bob")) == ()


def test_legacy_store_head_cannot_discard_other_pending_requests_on_rollback(tmp_path):
    import sqlite3

    first = MutationCommand(operation="upsert", entity_type="project_profile", entity_id="project-a",
        field_key="summary_cost_owner", expected_revision="1", payload={"new_value": "First draft"},
        idempotency_key="legacy-a", client_mutation_id="legacy-a")
    second = replace(first, entity_id="project-b", idempotency_key="new-b", client_mutation_id="new-b")
    a, b = pending_edit_request((first,)), pending_edit_request((second,))
    store = PendingHistoryStore(tmp_path)
    # Write the exact old single-slot representation, then upgrade to two slots.
    with sqlite3.connect(store.path) as connection:
        store._schema(connection)
        store._write(connection, ("org", "alice"), a)
    assert store.claim(("org", "alice"), b) == b
    # An older application clears only its own legacy head. The other encrypted
    # request must still exist when the current application opens again.
    with sqlite3.connect(store.path) as connection:
        store._write(connection, ("org", "alice"), None)
    assert store.read_all(("org", "alice")) == (b,)


@pytest.mark.parametrize("reason", ["identity_not_ready", "store_unavailable"])
def test_first_edit_reports_its_actual_gate_instead_of_claiming_a_previous_edit(qtbot, tmp_path, monkeypatch, reason):
    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    window, history = _window(qtbot, tmp_path, HistoryServer())
    window._v2_undo_stack = history
    window._v2_cloud_runtime_instance = lambda: window._v2_cloud_runtime
    starts = []
    window._v2_start_next_authoritative_mutation = lambda: starts.append(True)
    command = MutationCommand(operation="upsert", entity_type="project_profile", entity_id="project-a",
        expected_revision="1", payload={"new_value": "Fresh input"}, idempotency_key="first", client_mutation_id="first")
    if reason == "identity_not_ready":
        window._v2_cloud_account_id = ""
    else:
        def unavailable(_identity):
            raise OSError("synthetic unavailable encrypted local store")
        monkeypatch.setattr(history.store, "read_all", unavailable)
    assert not CloudAuthorityMixin._v2_dispatch_authoritative_mutation(window, command)
    error = window._v2_cloud_last_mutation_error
    assert error["code"] == ("history_identity_not_ready" if reason == "identity_not_ready" else "pending_store_unavailable")
    assert error["message_key"] != "undo_history.resolve_pending"
    assert not starts and not window.__dict__.get("_v2_cloud_mutation_queue")


def test_legacy_unknown_at_startup_does_not_block_a_new_explicit_same_field_edit(qtbot, tmp_path):
    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    original = MutationCommand(operation="upsert", entity_type="project_profile", entity_id="project-a",
        field_key="summary_cost_owner", expected_revision="1", payload={"new_value": "Old uncertain input"},
        idempotency_key="before-upgrade", client_mutation_id="before-upgrade")
    store = PendingHistoryStore(tmp_path)
    unknown = pending_edit_request((original,))
    store.claim(("org", "alice"), unknown)
    server = HistoryServer()
    server.get_mutation_receipt = lambda *args, **kwargs: {"state": "unknown", "results": ()}
    window, history = _window(qtbot, tmp_path, server)
    window._v2_undo_stack = history
    window._v2_cloud_runtime_instance = lambda: server
    window._v2_start_next_authoritative_mutation = lambda: None
    explicit = replace(original, payload={"new_value": "New explicit input"},
                       idempotency_key="after-upgrade", client_mutation_id="after-upgrade")
    assert CloudAuthorityMixin._v2_dispatch_authoritative_mutation(window, explicit)
    assert window._v2_cloud_mutation_queue[0]["command"] == explicit
    assert explicit.expected_revision == original.expected_revision, "unknown edits must not authorize OCC rebasing"
    assert store.read_all(("org", "alice")) == (unknown,)
    assert server.requests == []


@pytest.mark.parametrize("completion", ["retry", "account_changed", "confirmed_elsewhere", "reset"])
def test_explicit_retry_click_during_read_only_poll_is_not_silently_dropped(qtbot, tmp_path, completion):
    from threading import Event

    from costflow.views.undo_history_menu import UndoHistoryMenu

    command = MutationCommand(operation="upsert", entity_type="project_profile", entity_id="project-a",
        expected_revision="1", payload={"new_value": "Preserved input"},
        idempotency_key="explicit-retry", client_mutation_id="explicit-retry")
    request = pending_edit_request((command,))
    PendingHistoryStore(tmp_path).claim(("org", "alice"), request)
    server = HistoryServer()
    server.get_mutation_receipt = lambda *args, **kwargs: {"state": "unknown", "results": ()}
    writes = []
    server.submit_mutation = lambda command, **kwargs: (writes.append(command) or SimpleNamespace(revision="2"))
    window, history = _window(qtbot, tmp_path, server)
    started = Event()
    original_read = server.get_edit_history
    server.release.clear()

    def wait_read(**kwargs):
        started.set()
        assert server.release.wait(5)
        return original_read(**kwargs)

    server.get_edit_history = wait_read
    history.refresh()
    qtbot.waitUntil(started.is_set)
    menu = UndoHistoryMenu(history, "undo", window)
    menu._populate()
    assert menu._content._targets == [-1] and not history._available()
    menu._content._list.itemClicked.emit(menu._content._list.item(0))
    assert writes == []
    if completion == "account_changed":
        window._v2_cloud_account_id = "bob"
    elif completion == "confirmed_elsewhere":
        assert history.store.clear(("org", "alice"), request)
    elif completion == "reset":
        history.reset()
    server.release.set()
    if completion == "retry":
        qtbot.waitUntil(lambda: len(writes) == 1 and history.worker is None)
        assert writes == [command]
        assert history.store.read(("org", "alice")) is None
    else:
        qtbot.waitUntil(lambda: history.worker is None)
        qtbot.wait(150)
        assert writes == []


@pytest.mark.parametrize("failure", ["timeout_before_commit", "server_500"])
def test_clean_start_first_request_creates_unknown_state_only_after_failure(qtbot, tmp_path, failure):
    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
    from costflow.workers.cloud_runtime_worker import CloudMutationWorker

    server = HistoryServer()
    calls = []
    server.ensure_session_ready = lambda: SimpleNamespace(active=True)
    server.get_mutation_receipt = lambda pending, **kwargs: {"state": "unknown", "results": ()}

    def failed_first(command, *, expected_user_id=""):
        assert expected_user_id == "alice"
        calls.append(command)
        error = TimeoutError("synthetic failure before a transaction")
        if failure == "server_500":
            error.status_code = 500
        raise error

    server.submit_mutation = failed_first
    window, history = _window(qtbot, tmp_path, server)
    window._v2_undo_stack = history
    window._v2_cloud_runtime_instance = lambda: server
    starts = []
    window._v2_start_next_authoritative_mutation = lambda: starts.append(True)
    command = MutationCommand(operation="upsert", entity_type="project_profile", entity_id="project-a",
        field_key="summary_cost_owner", expected_revision="1", payload={"new_value": "Fresh first input"},
        idempotency_key="first-user-edit", client_mutation_id="first-user-edit")
    assert history.store.read(("org", "alice")) is None and history.pending is None
    assert CloudAuthorityMixin._v2_dispatch_authoritative_mutation(window, command)
    assert starts == [True] and calls == []
    entry = window._v2_cloud_mutation_queue.pop(0)
    entry["generation"] = 1
    window._v2_cloud_active_mutation = entry
    window._v2_take_active_mutation = MethodType(CloudAuthorityMixin._v2_take_active_mutation, window)
    worker = CloudMutationWorker(runtime=server, command=command, generation=1,
        pending_store=history.store, pending_identity=("org", "alice"), parent=window)
    window._v2_cloud_mutation_worker = worker
    worker.failed.connect(lambda generation, error: CloudAuthorityMixin._v2_on_authoritative_mutation_failed(window, generation, error))
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    qtbot.waitUntil(lambda: history.worker is None and history.pending is not None)
    assert calls == [command]
    assert history.store.read(("org", "alice")) == pending_edit_request((command,))
    independent = replace(command, entity_id="project-b", idempotency_key="independent-after-first-failure", client_mutation_id="independent-after-first-failure")
    assert CloudAuthorityMixin._v2_dispatch_authoritative_mutation(window, independent)
    assert window._v2_cloud_mutation_queue[-1]["command"] == independent
    assert calls == [command], "a history refresh must not replay an unknown first edit"
