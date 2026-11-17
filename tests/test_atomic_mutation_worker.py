"""Desktop batch entry sends one authenticated request and never falls back to partial edits."""

import json
from types import SimpleNamespace

import httpx
import pytest

from costflow.services.cloud_runtime import (
    HttpCloudRuntime,
    HttpxCloudRuntimeAdapter,
    MutationCommand,
    SessionReady,
    VerifiedSnapshotStore,
    canonical_content_hash,
)
from costflow.workers.cloud_runtime_worker import CloudMutationWorker


def _commands():
    return tuple(MutationCommand(
        operation="upsert", entity_type="off_process_cost", entity_id=f"row-{index}", field_key="amount",
        expected_revision="1", payload={"project_id": "project-1", "new_value": "150"},
        idempotency_key=f"edit-{index}", client_mutation_id=f"edit-{index}",
    ) for index in range(2))


def test_worker_posts_one_batch_and_reuses_its_identity(qtbot, tmp_path):
    requests = []

    def handle(request):
        requests.append(request)
        body = json.loads(request.content)
        assert request.url.path == "/mutations/batch"
        assert request.headers["X-CostFlow-Actor-Session-Id"] == "session"
        assert request.headers["Idempotency-Key"] == body["idempotency_key"]
        assert len(body["commands"]) == 2
        return httpx.Response(200, json={"batch_id": body["idempotency_key"], "mutations": [
            {"revision": 2, "event_sequence": index + 1, "authoritative": command["payload"],
             "content_hash": canonical_content_hash(command["payload"])}
            for index, command in enumerate(body["commands"])
        ]})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://atomic.invalid", token_provider=lambda: "test-token",
        session_id_provider=lambda: "session",
        session_registrar=lambda: SessionReady(user_id="alice", session_id="session", active=True), client=client,
    )
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "batch-cache.sqlite"))
    results, errors = [], []
    worker = CloudMutationWorker(runtime=runtime, command=_commands(), generation=7)
    worker.completed.connect(lambda generation, result: results.append((generation, result)))
    worker.failed.connect(lambda generation, error: errors.append(error))
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    assert not errors and len(results) == 1 and len(results[0][1]) == 2
    assert results[0][0] == 7 and len(requests) == 1
    runtime.submit_mutations(_commands())
    assert requests[0].content == requests[1].content
    client.close()


def test_worker_refuses_nonatomic_fallback_before_any_child_is_sent(qtbot):
    calls, errors, completed = [], [], []
    runtime = SimpleNamespace(ensure_session_ready=lambda: SimpleNamespace(active=True),
                              submit_mutation=lambda command: calls.append(command))
    worker = CloudMutationWorker(runtime=runtime, command=_commands(), generation=1)
    worker.failed.connect(lambda generation, error: errors.append(error))
    worker.completed.connect(lambda generation, result: completed.append(result))
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    assert len(errors) == 1 and "atomic" in str(errors[0])
    assert not calls and not completed


@pytest.mark.parametrize("closed, rejected, elsewhere", [(False, False, False), (True, False, False), (False, True, False), (False, False, True)])
def test_payment_dialog_unknown_result_recovers_original_request_and_ack(qtbot, tmp_path, closed, rejected, elsewhere):
    import weakref

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
    from costflow.views.off_process_payment_dialog import OffProcessPaymentDialog
    from tests.test_personal_edit_history_ui import HistoryServer, _window

    server = HistoryServer()
    server.ensure_session_ready = lambda: SimpleNamespace(active=True)
    calls = []

    def submit(commands, *, expected_user_id=""):
        assert expected_user_id == "alice"
        calls.append(tuple(commands))
        if len(calls) == 1:
            raise TimeoutError("the result is unknown")
        if rejected:
            error = RuntimeError("rejected")
            error.status_code = 422
            raise error
        return tuple(SimpleNamespace(revision="2") for _ in commands)

    server.submit_mutations = submit
    window, history = _window(qtbot, tmp_path, server)
    window._v2_undo_stack = history
    dialog = OffProcessPaymentDialog([], on_save=lambda rows: True, on_delete=lambda row: True)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.add_button.click()
    dialog.table.item(0, 2).setText("30")
    dialog.save_button.click()
    entry = {"command": _commands(), "context": {"mutation_dialog": weakref.ref(dialog)}}
    window._v2_take_active_mutation = lambda generation: entry
    worker = CloudMutationWorker(runtime=server, command=_commands(), generation=1,
                                 pending_store=history.store, pending_identity=("org", "alice"))
    worker.failed.connect(lambda generation, error: CloudAuthorityMixin._v2_on_authoritative_mutation_failed(window, generation, error))
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    qtbot.waitUntil(lambda: bool(history.pending) and history.worker is None)
    assert dialog.isVisible() and not dialog.save_button.isEnabled() and dialog.status.text()
    # An unknown result releases the busy surface through a read; it does not
    # discard or rebase the retained write. Confirmation requires a later read.
    assert window.refreshes == [{"preserve_verified_surface": True}]
    if closed:
        dialog.reject()
        dialog.deleteLater()
        qtbot.waitUntil(lambda: dialog._closed)
    if elsewhere:
        _, recovery = _window(qtbot, tmp_path, server)
    else:
        recovery = history
    recovery.setIndex(-1)
    qtbot.waitUntil(lambda: recovery.worker is None and recovery.pending is None)
    if elsewhere:
        history.refresh()
        qtbot.waitUntil(lambda: history.worker is None and history.pending is None)
    assert len(calls) == 2 and calls[0] == calls[1]
    assert history.store.read(("org", "alice")) is None
    if not closed:
        if elsewhere:
            assert dialog.isVisible() and not dialog.save_button.isEnabled()
            assert dialog.status.text() and window.refreshes == [{"preserve_verified_surface": True}] * 2
            assert "_v2_cloud_pending_retry_entry" not in window.__dict__
            for _ in range(3):
                history.refresh()
                qtbot.waitUntil(lambda: history.worker is None)
                assert window.refreshes == [{"preserve_verified_surface": True}] * 2
                assert len(calls) == 2 and calls[0] == calls[1]
        elif rejected:
            assert dialog.isVisible() and dialog.save_button.isEnabled() and dialog.table.item(0, 2).text() == "30"
            assert dialog.status.text()
        else:
            assert not dialog.isVisible() and dialog.result() == dialog.DialogCode.Accepted


@pytest.mark.parametrize("single", [False, True])
def test_lost_batch_response_recovers_original_request_from_menu_after_reopen(qtbot, tmp_path, single):
    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
    from costflow.services.edit_history_pending import PendingHistoryStore
    from tests.test_personal_edit_history_ui import HistoryServer, _window

    server = HistoryServer()
    server.ensure_session_ready = lambda: SimpleNamespace(active=True)
    requests, receipts = [], set()
    commands = _commands()[:1] if single else _commands()
    dispatched = commands[0] if single else commands

    def submit(commands, *, expected_user_id=""):
        assert expected_user_id == "alice"
        keys = tuple(command.idempotency_key for command in commands)
        requests.append(keys)
        receipts.add(keys)
        if len(requests) == 1:
            raise TimeoutError("response lost after atomic commit")
        return tuple(SimpleNamespace(revision="2") for _ in commands)

    if single:
        server.submit_mutation = lambda command, **kwargs: submit((command,), **kwargs)[0]
    else:
        server.submit_mutations = submit
    window, history = _window(qtbot, tmp_path, server)
    window._v2_undo_stack = history
    window._v2_take_active_mutation = lambda _generation: {"command": dispatched}
    worker = CloudMutationWorker(runtime=server, command=dispatched, generation=1,
        pending_store=history.store, pending_identity=("org", "alice"))
    worker.failed.connect(lambda generation, error: CloudAuthorityMixin._v2_on_authoritative_mutation_failed(
        window, generation, error))
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    qtbot.waitUntil(lambda: bool(history.pending) and history.worker is None)
    pending = history.pending
    assert pending["kind"] == ("mutation_single" if single else "mutation_batch")
    assert window._v2_cloud_last_mutation_error == ""
    assert b"edit-0" not in PendingHistoryStore(tmp_path).path.read_bytes()
    history.reset()
    _, reopened = _window(qtbot, tmp_path, server)
    assert reopened.pending == pending and reopened.canUndo()
    assert reopened.history_items("undo")[0][1] == -1
    reopened.setIndex(-1)
    qtbot.waitUntil(lambda: reopened.worker is None and reopened.pending is None)
    assert requests == [tuple(command.idempotency_key for command in commands)] * 2
    assert len(receipts) == 1 and reopened.store.read(("org", "alice")) is None


def test_queued_paste_and_following_edit_use_the_last_confirmed_own_revision():
    from dataclasses import replace

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    initial = _commands()[0]
    pasted = (replace(initial, field_key="cost_item", idempotency_key="paste-item"),
              replace(initial, field_key="payee", idempotency_key="paste-payee"))
    other = replace(initial, expected_revision="9", idempotency_key="external-version")
    window = SimpleNamespace(_v2_cloud_mutation_queue=[{"command": pasted}, {"command": other}])
    CloudAuthorityMixin._v2_rebase_queued_entity_mutations(window, {"command": initial}, SimpleNamespace(revision="2"))
    pending = window._v2_cloud_mutation_queue[0]["command"]
    assert [command.expected_revision for command in pending] == ["2", "2"]
    assert [command.idempotency_key for command in pending] == ["paste-item", "paste-payee"]
    assert window._v2_cloud_mutation_queue[1]["command"] == other
    following = replace(initial, expected_revision="2", field_key="remark", idempotency_key="following")
    window._v2_cloud_mutation_queue = [{"command": following}]
    CloudAuthorityMixin._v2_rebase_queued_entity_mutations(window, {"command": pending},
                                                         (SimpleNamespace(revision="3"), SimpleNamespace(revision="4")))
    assert window._v2_cloud_mutation_queue[0]["command"].expected_revision == "4"


def test_confirmed_batch_resumes_queue_even_when_menu_read_fails(qtbot, tmp_path):
    from types import MethodType

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
    from costflow.services.pending_edit import pending_batch_request
    from tests.test_personal_edit_history_ui import HistoryServer, _window

    server = HistoryServer()
    server.submit_mutations = lambda commands, **kwargs: (SimpleNamespace(revision="2"), SimpleNamespace(revision="2"))
    window, history = _window(qtbot, tmp_path, server)
    request = pending_batch_request(_commands())
    history.store.claim(("org", "alice"), request)
    history.refresh()
    qtbot.waitUntil(lambda: history.pending == request and history.worker is None)
    original_read = server.get_edit_history
    failures = [True]

    def flaky_history_read(**kwargs):
        if failures:
            failures.pop()
            raise TimeoutError("menu read failed after successful batch response")
        return original_read(**kwargs)

    server.get_edit_history = flaky_history_read
    window._v2_cloud_mutation_queue = [{"command": _commands()[0]}]
    window._v2_rebase_queued_entity_mutations = MethodType(CloudAuthorityMixin._v2_rebase_queued_entity_mutations, window)
    resumed = []

    def resume():
        resumed.append(window._v2_cloud_mutation_queue.pop()["command"])

    window._v2_start_next_authoritative_mutation = resume
    history.setIndex(-1)
    qtbot.waitUntil(lambda: bool(resumed) and history.worker is None and history.identity is not None)
    assert resumed[0].expected_revision == "2"
    assert history.store.read(("org", "alice")) is None
    assert history.pending is None and history.canUndo()
    assert window.refreshes == [{"preserve_verified_surface": True}]


def test_invalid_forward_edit_is_rejected_before_claiming_recovery_slot(tmp_path):
    from dataclasses import replace

    from costflow.services.edit_history_pending import PendingHistoryStore
    from costflow.services.pending_edit import pending_edit_request, submit_pending_edit

    store = PendingHistoryStore(tmp_path)
    invalid = replace(_commands()[0], expected_revision="")
    with pytest.raises(ValueError, match="expected revision"):
        submit_pending_edit(SimpleNamespace(), pending_edit_request((invalid,)), store, ("org", "alice"))
    assert store.read(("org", "alice")) is None


def test_only_own_active_window_can_queue_behind_an_in_flight_edit(qtbot, tmp_path):
    from costflow.services.pending_edit import pending_edit_request
    from tests.test_personal_edit_history_ui import HistoryServer, _window

    server = HistoryServer()
    first_window, first = _window(qtbot, tmp_path, server)
    _, second = _window(qtbot, tmp_path, server)
    command = _commands()[0]
    request = pending_edit_request((command,))
    first.store.claim(("org", "alice"), request)
    first_window._v2_cloud_active_mutation = {"command": command}
    first_window._v2_cloud_mutation_worker = SimpleNamespace()
    assert first.blocks_new_edits() is False
    assert second.blocks_new_edits() is True
    first.refresh()
    qtbot.waitUntil(lambda: first.worker is None)
    assert first.pending is None
    first_window._v2_cloud_active_mutation = None
    first_window._v2_cloud_mutation_worker = None
    assert first.blocks_new_edits() is True
    assert first.pending == request


@pytest.mark.parametrize("cleared_before_callback", [False, True])
def test_claim_collision_retains_the_unsent_edit_in_its_window_queue(qtbot, tmp_path, cleared_before_callback):
    from dataclasses import replace

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
    from costflow.services.pending_edit import (
        PendingEditInProgress,
        pending_edit_request,
        submit_pending_edit,
    )
    from tests.test_personal_edit_history_ui import HistoryServer, _window

    server = HistoryServer()
    sent = []
    server.submit_mutation = lambda command: sent.append(command)
    window, history = _window(qtbot, tmp_path, server)
    window._v2_undo_stack = history
    first, second = _commands()
    # Distinct user intents no longer share one global slot. An attempted reuse
    # of the same identity for another payload must still be stopped before HTTP.
    second = replace(second, entity_id=first.entity_id, idempotency_key=first.idempotency_key,
                     client_mutation_id=first.client_mutation_id,
                     payload={**first.payload, "new_value": "different intent with same key"})
    entry = {"command": second, "context": {}}
    window._v2_take_active_mutation = lambda generation: entry
    history.store.claim(("org", "alice"), pending_edit_request((first,)))
    with pytest.raises(PendingEditInProgress) as caught:
        submit_pending_edit(server, pending_edit_request((second,)), history.store, ("org", "alice"))
    if cleared_before_callback:
        history.store.clear(("org", "alice"), pending_edit_request((first,)))
    CloudAuthorityMixin._v2_on_authoritative_mutation_failed(window, 1, caught.value)
    assert not sent
    assert window._v2_cloud_mutation_queue == [entry]
    if not cleared_before_callback:
        # The conflicting same-ID input is not a successful draft write, so no
        # waiting/refresh callback runs. The original durable fence must survive.
        assert history.store.read_all(("org", "alice")) == (pending_edit_request((first,)),)
        assert window._v2_cloud_last_mutation_error == {"message_key": "status.cloud.draft_store_failed"}
        assert history.store.drafts(("org", "alice")) == []
    history.store.clear(("org", "alice"), pending_edit_request((first,)))
    resumed = []
    window._v2_start_next_authoritative_mutation = lambda: resumed.append(window._v2_cloud_mutation_queue.pop(0))
    history.refresh()
    qtbot.waitUntil(lambda: history.worker is None and not history.pending and bool(resumed))
    assert resumed == [entry]
    assert resumed[0]["command"].expected_revision == second.expected_revision
    assert history.canUndo()


@pytest.mark.parametrize("queued_newer", [False, True])
@pytest.mark.parametrize("write_fails", [False, True])
def test_claim_collision_draft_write_failure_keeps_local_failure_visible(qtbot, tmp_path, monkeypatch, queued_newer, write_fails):
    import sqlite3
    from dataclasses import replace
    from types import MethodType

    from PyQt6.QtWidgets import QLabel, QWidget

    from costflow.app.controllers import cloud_authority
    from costflow.services.edit_history_pending import PendingHistoryStore
    from costflow.services.i18n import t
    from costflow.services.pending_edit import PendingEditInProgress, pending_edit_request
    from costflow.services.queued_edits import draft_record
    from costflow.views.grid import Grid, GridRow
    from costflow.views.grid_columns import ViewMode
    from tests.test_cloud_runtime import _Protector

    command = _commands()[0]
    entry = {"command": command, "context": {}, "generation": 1}
    newer = {"command": replace(command, idempotency_key="newer-input", client_mutation_id="newer-input",
                                 payload={**command.payload, "new_value": "200"}),
             "context": {"proposed_value": "200"}}
    identity = ("org", "alice")
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    original = draft_record(entry, "inflight")
    store.save_draft(identity, original)
    saved = [original]
    if queued_newer:
        saved.append(draft_record(newer, "queued"))
        store.save_draft(identity, saved[-1])
    pending = pending_edit_request((_commands()[1],))
    store.claim(identity, pending)
    notices, refreshes = [], []
    history = SimpleNamespace(store=store, blocks_new_edits=lambda: False,
                              request_refresh=lambda: refreshes.append(True))
    window = QWidget()
    qtbot.addWidget(window)
    window._v2_undo_stack = history
    window._v2_cloud_org_id, window._v2_cloud_account_id = identity
    window._v2_cloud_active_mutation = entry
    window._v2_cloud_mutation_queue = [newer] if queued_newer else []
    window._v2_notify_mutation_dialog = lambda *args: notices.append(args)
    window.lbl_table_hint = QLabel(t("status.cloud.saving_change"), window)
    grid = Grid(window)
    grid.set_view_mode(ViewMode.FLOW)
    row = GridRow(row_id="visible", record_id=1, level=0, cells={"split_amount": "200.00"})
    grid.set_rows([row])
    for name in ("_v2_take_active_mutation", "_v2_save_edit_draft", "_v2_restore_cloud_mutation_failure_hint",
                 "_v2_isolated_failed_leaf_contexts"):
        setattr(window, name, MethodType(getattr(cloud_authority.CloudAuthorityMixin, name), window))
    monkeypatch.setattr(cloud_authority, "log_exception", lambda *args, **kwargs: None)

    with sqlite3.connect(store.path) as blocker:
        if write_fails:
            blocker.execute("begin exclusive")
        cloud_authority.CloudAuthorityMixin._v2_on_authoritative_mutation_failed(
            window, 1, PendingEditInProgress("synthetic claim collision"))
    assert window._v2_cloud_mutation_queue == ([entry, newer] if queued_newer else [entry])
    assert entry["command"] is command and newer["command"].payload["new_value"] == "200"
    assert row.cells["split_amount"] == "200.00"
    if write_fails:
        assert window._v2_cloud_last_mutation_error == {"message_key": "status.cloud.draft_store_failed"}
        assert t("status.cloud.draft_store_failed") in window.lbl_table_hint.text()
        assert "#b3261e" in window.lbl_table_hint.styleSheet()
        assert not notices, "A failed local write must not advertise a newly persisted waiting state"
        assert not refreshes
    else:
        assert window._v2_cloud_last_mutation_error == ""
        assert notices == [(entry, "waiting")] and refreshes == [True]
        saved[0] = {**original, "status": "uncertain"}  # Classification is a separate change.
    assert window._v2_cloud_active_mutation is None
    reopened = PendingHistoryStore(tmp_path, protector=_Protector())
    assert reopened.drafts(identity) == saved and reopened.read_all(identity) == (pending,)
