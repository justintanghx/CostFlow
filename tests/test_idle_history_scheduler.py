from time import sleep

from costflow.services.cloud_runtime import CloudRuntimeAuthError, MutationCommand
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.pending_edit import pending_edit_request
from tests.test_personal_edit_history_ui import HistoryServer, _window


def test_pending_gate_notifications_cannot_restart_receipt_backoff(qtbot, tmp_path):
    command = MutationCommand(
        operation="upsert",
        entity_type="project_profile",
        entity_id="project-a",
        expected_revision="1",
        payload={"new_value": "retained"},
        idempotency_key="original",
        client_mutation_id="original",
    )
    original = pending_edit_request((command,))
    PendingHistoryStore(tmp_path).claim(("org", "alice"), original)
    server = HistoryServer()
    calls = []
    server.get_mutation_receipt = lambda *args, **kwargs: (
        calls.append(args[0]) or {"state": "unknown", "results": ()}
    )
    window, history = _window(qtbot, tmp_path, server)
    history.timer.stop()
    history.timer.setInterval(100)
    calls.clear()
    read = server.get_edit_history

    def slow_read(**kwargs):
        sleep(0.25)
        return read(**kwargs)

    server.get_edit_history = slow_read
    history.changed.connect(history.blocks_new_edits)
    history.refresh()
    qtbot.wait(1000)
    assert len(calls) == 1, "a busy-state notification recursively bypassed receipt backoff"
    assert history.store.read_all(("org", "alice")) == (original,)
    assert server.requests == []


def test_authentication_failure_preserves_request_and_stops_background_poll(qtbot, tmp_path):
    command = MutationCommand(
        operation="upsert",
        entity_type="project_profile",
        entity_id="project-a",
        expected_revision="1",
        payload={"new_value": "retained"},
        idempotency_key="original",
        client_mutation_id="original",
    )
    original = pending_edit_request((command,))
    PendingHistoryStore(tmp_path).claim(("org", "alice"), original)
    server = HistoryServer()
    server.get_mutation_receipt = lambda *args, **kwargs: {"state": "unknown", "results": ()}
    window, history = _window(qtbot, tmp_path, server)
    history.timer.stop()
    history.receipt_retry_ms = 50
    errors = []
    window._v2_handle_cloud_auth_failure = errors.append

    def auth_failure(**kwargs):
        raise CloudRuntimeAuthError("synthetic session loss", code="session_expired")

    server.get_edit_history = auth_failure
    history.refresh()
    qtbot.wait(250)
    assert len(errors) == 1
    assert not history.timer.isActive()
    assert history.store.read_all(("org", "alice")) == (original,)


def test_block_checks_do_not_postpone_existing_recovery_timer(qtbot, tmp_path):
    command = MutationCommand(
        operation="upsert",
        entity_type="project_profile",
        entity_id="project-a",
        expected_revision="1",
        payload={"new_value": "retained"},
        idempotency_key="original",
        client_mutation_id="original",
    )
    PendingHistoryStore(tmp_path).claim(("org", "alice"), pending_edit_request((command,)))
    server = HistoryServer()
    server.get_mutation_receipt = lambda *args, **kwargs: {"state": "unknown", "results": ()}
    window, history = _window(qtbot, tmp_path, server)
    history.timer.start(5000)
    qtbot.wait(200)
    before = history.timer.remainingTime()
    for _ in range(30):
        history.blocks_new_edits()
    assert history.timer.remainingTime() > 4000
    assert history.timer.remainingTime() <= before + 2


def test_transient_history_read_failure_resumes_original_receipt_without_click(qtbot, tmp_path):
    command = MutationCommand(
        operation="upsert",
        entity_type="project_profile",
        entity_id="project-a",
        expected_revision="1",
        payload={"new_value": "retained"},
        idempotency_key="original",
        client_mutation_id="original",
    )
    original = pending_edit_request((command,))
    PendingHistoryStore(tmp_path).claim(("org", "alice"), original)
    server = HistoryServer()
    server.get_mutation_receipt = lambda *args, **kwargs: {"state": "unknown", "results": ()}
    window, history = _window(qtbot, tmp_path, server)
    history.timer.stop()
    history.receipt_retry_ms = 50
    original_read = server.get_edit_history
    reads = []

    def fail_once(**kwargs):
        reads.append(True)
        if len(reads) == 1:
            raise TimeoutError("synthetic temporary network loss")
        return original_read(**kwargs)

    server.get_edit_history = fail_once
    history.refresh()
    qtbot.wait(400)
    assert len(reads) >= 2
    assert history.identity == history._scope()
    assert history.store.read_all(("org", "alice")) == (original,)
    assert server.requests == []
