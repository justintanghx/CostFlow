"""Real Qt menu entry and asynchronous personal-history completion."""

import json
from copy import deepcopy
from threading import Event

import pytest
from PyQt6.QtCore import QThread
from PyQt6.QtWidgets import QApplication, QLabel, QLineEdit, QWidget

from costflow.app.controllers.edit_history import PersonalEditHistory
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.edit_history_protocol import verified_history
from costflow.views.undo_history_menu import UndoHistoryMenu


@pytest.mark.parametrize("deleted_owner", ["window", "history", "worker"])
def test_completed_history_callback_does_not_access_destroyed_owner(qtbot, tmp_path, deleted_owner):
    from PyQt6 import sip

    window = QWidget()
    window.script_dir = lambda: tmp_path
    window._v2_cloud_runtime = None
    controller = PersonalEditHistory(window)
    controller._run(None, lambda: {"history": {"revision": 1, "undo": [], "redo": []}})
    worker = controller.worker
    # Complete the real thread without delivering its queued GUI callback.
    assert worker.wait(5000)
    sip.delete({"window": window, "history": controller, "worker": worker}[deleted_owner])
    # A queued Python closure can outlive its QObject parent. pytest-qt must
    # observe no deleted-object exception when the pending signal is delivered.
    try:
        qtbot.wait(10)
        if deleted_owner != "window":
            assert window._v2_edit_history_worker is None
        if deleted_owner == "worker":
            assert controller.worker is None
            controller._run(None, lambda: {"history": {"revision": 2, "undo": [], "redo": []}})
            qtbot.waitUntil(lambda: controller.worker is None)
            assert controller.history["revision"] == 2
    finally:
        if not sip.isdeleted(window):
            sip.delete(window)


def _history():
    return {"revision": 4, "undo": [
        {"action_id": str(index), "description": {"zh": f"项目 · 流程 {index} · 编辑", "en": f"Project · Flow {index} · Edit"}}
        for index in (4, 3, 2, 1)
    ], "redo": []}


class HistoryServer:
    def __init__(self):
        self.history = _history()
        self.receipts = {}
        self.requests = []
        self.release = Event()
        self.release.set()
        self.lose_reply = False

    def get_edit_history(self, *, expected_user_id=""):
        return deepcopy(self.history)

    def move_edit_history(self, request, *, expected_user_id=""):
        assert expected_user_id == "alice"
        self.requests.append(deepcopy(request))
        assert self.release.wait(5), "test did not release the pending request"
        key = request["idempotency_key"]
        if key not in self.receipts:
            direction = request["direction"]
            actions = self.history[direction]
            count = next(index for index, item in enumerate(actions) if item["action_id"] == request["target_action_id"]) + 1
            other = "redo" if direction == "undo" else "undo"
            self.history = {
                "revision": self.history["revision"] + 1, direction: actions[count:],
                other: [*reversed(actions[:count]), *self.history[other]],
            }
            self.receipts[key] = {"history": deepcopy(self.history), "direction": direction}
        if self.lose_reply:
            self.lose_reply = False
            raise TimeoutError("test lost the response after commit")
        return deepcopy(self.receipts[key])


def _close_history_window(window):
    """Drain fake-window workers before pytest-qt deletes their QObject parent."""
    server = window._v2_cloud_runtime
    window._v2_cloud_runtime = None
    histories = window.findChildren(PersonalEditHistory)
    for history in histories:
        history.reset()
    if server is not None:
        server.release.set()
    for worker in window.findChildren(QThread):
        worker.requestInterruption()
        assert worker.wait(5000), "history worker did not finish before window deletion"
    QApplication.processEvents()
    for history in histories:
        history.reset()


def _window(qtbot, tmp_path, server):
    window = QWidget()
    qtbot.addWidget(window, before_close_func=_close_history_window)
    window.script_dir = lambda: tmp_path
    window._v2_cloud_runtime = server
    window._v2_cloud_org_id = "org"
    window._v2_cloud_account_id = "alice"
    window._v2_cloud_transport_epoch = 1
    window._v2_cloud_project_id = "project-1"
    window.lbl_table_hint = QLabel(window)
    window.refreshes = []
    window._v2_request_authoritative_view = lambda **kwargs: window.refreshes.append(kwargs)
    from types import MethodType

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    window._v2_notify_mutation_dialog = lambda *args: CloudAuthorityMixin._v2_notify_mutation_dialog(window, *args)
    # Dispatch and durable draft saving now share the real failed-leaf fence.
    # Keep the existing authenticated history/store instead of bypassing it.
    for name in ("_v2_isolated_failed_leaf_contexts", "_v2_isolated_failed_leaf_cells",
                 "_v2_isolated_failed_leaf_allows"):
        setattr(window, name, MethodType(getattr(CloudAuthorityMixin, name), window))
    window._v2_save_edit_draft = MethodType(CloudAuthorityMixin._v2_save_edit_draft, window)
    window._v2_update_cloud_grid_editability = MethodType(CloudAuthorityMixin._v2_update_cloud_grid_editability, window)
    controller = PersonalEditHistory(window)
    controller.refresh()
    qtbot.waitUntil(lambda: controller.worker is None and controller.identity is not None)
    return window, controller


def test_window_teardown_drains_late_history_refresh_before_parent_deletion(qtbot, tmp_path):
    server = HistoryServer()
    window, history = _window(qtbot, tmp_path, server)
    started, finished = Event(), Event()
    server.release.clear()

    def read_history(**kwargs):
        started.set()
        assert server.release.wait(5)
        finished.set()
        return deepcopy(server.history)

    server.get_edit_history = read_history
    history.request_refresh()
    qtbot.waitUntil(started.is_set)
    history.refresh()
    assert history.refresh_again and history.worker is not None
    _close_history_window(window)
    assert finished.is_set() and history.worker is None
    assert history.identity is None and not history.timer.isActive()
    assert not any(worker.isRunning() for worker in window.findChildren(QThread))


def test_location_menu_navigates_explicitly_then_selects_the_verified_cell(qtbot, tmp_path):
    from costflow.app.controllers.filtering import FilteringMixin
    from costflow.services.cloud_runtime import CloudScope
    from costflow.services.cloud_view_authority import ValidatedViewSnapshot
    from costflow.services.i18n import t
    from costflow.views.grid import Grid, GridRow
    from costflow.views.grid_columns import ViewMode

    server = HistoryServer()
    server.history["undo"][0].update(project_ids=["project-2"], location={
        "view_key": "flow", "entity_type": "split_row", "entity_id": "leaf", "field_key": "split_amount"})
    window, history = _window(qtbot, tmp_path, server)
    grid = Grid(parent=window)
    grid.set_view_mode(ViewMode.FLOW)
    window._v2_dyn_grid, window._v2_view_mode = grid, ViewMode.COST_CODE
    window.show()
    window._v2_jump_to_cell = lambda *args: FilteringMixin._v2_jump_to_cell(window, *args)
    navigation = []

    def navigate(scope, mode):
        navigation.append((scope.keys(), mode))
        window._v2_cloud_project_id = scope.scope_key
        window._v2_view_mode = ViewMode(mode)

    window._nav_apply_scoped = navigate
    menu = UndoHistoryMenu(history, "undo", window)
    menu._populate()
    menu._location_menu.actions()[0].trigger()
    assert navigation == [(("project-2",), "flow")] and not server.requests
    assert history.locator.timer.isActive()
    row = {"row_key": "leaf", "entity_type": "split_row", "entity_id": "leaf", "values": {}}
    scope = CloudScope("alice", "org", "project-2", "flow")
    window._v2_cloud_snapshot = ValidatedViewSnapshot(
        scope=scope, revision="new", content_hash="hash", event_sequence=1, projection_revision="new",
        state="ready", presentation_contract_version="v3", missing_requirements=(), payload={"rows": [row]},
        rows=(row,), presentation={}, preferences={}, preferences_revision="")
    grid.set_rows([GridRow(row_id="leaf", record_id=2, level=0, cells={"split_amount": "150"})])
    qtbot.waitUntil(lambda: not history.locator.timer.isActive())
    assert grid.currentIndex().row() == 0 and window.lbl_table_hint.text() == t("undo_history.located")
    assert history.index() == 4 and not server.requests  # Navigation never moves the history cursor.
    grid.setRowHidden(0, True)  # Folding hides a row without removing it from the model.
    menu._location_menu.actions()[0].trigger()
    assert window.lbl_table_hint.text() == t("undo_history.location_unavailable")
    grid.setRowHidden(0, False)
    column = next(i for i, col in enumerate(grid.grid_model().columns()) if col.key == "split_amount")
    grid.setColumnHidden(column, True)
    menu._location_menu.actions()[0].trigger()
    assert window.lbl_table_hint.text() == t("undo_history.location_unavailable")
    grid.setColumnHidden(column, False)
    grid.set_rows([])  # The matching authoritative row is now filtered out.
    menu._location_menu.actions()[0].trigger()
    assert window.lbl_table_hint.text() == t("undo_history.location_unavailable")
    assert grid.grid_model().rows() == [] and len(navigation) == 1
    # Column edits locate their header even when filtering leaves no data rows.
    from costflow.app.controllers.edit_history_location import EditHistoryLocator
    location = {"entity_type": "custom_column", "entity_id": "col-id", "column_key": "split_amount"}
    assert EditHistoryLocator._select(window, window._v2_cloud_snapshot, location, "project-2", ViewMode.FLOW)
    grid.setColumnHidden(column, True)
    assert not EditHistoryLocator._select(window, window._v2_cloud_snapshot, location, "project-2", ViewMode.FLOW)
    window._v2_cloud_snapshot = None
    menu._location_menu.actions()[0].trigger()
    history.reset()
    assert not history.locator.timer.isActive() and history.locator.target is None


def test_cloud_menu_moves_cumulative_range_only_after_ack_and_keeps_cross_view_history(qtbot, tmp_path):
    server = HistoryServer()
    window, history = _window(qtbot, tmp_path, server)
    window._v2_cloud_project_id = "project-2"
    history.clear()
    assert history.index() == 4
    menu = UndoHistoryMenu(history, "undo", window)
    menu._populate()
    assert menu._content._list.count() == 4
    server.release.clear()
    try:
        menu._on_step_chosen(menu._content._targets[2])
        assert history.index() == 4
        assert not history.canUndo() and not history.canRedo()
        assert not window.refreshes
    finally:
        server.release.set()
    qtbot.waitUntil(lambda: history.worker is None)
    assert history.index() == 1 and len(history.history["redo"]) == 3
    assert window.refreshes == [{"preserve_verified_surface": True}]
    redo = UndoHistoryMenu(history, "redo", window)
    redo._populate()
    redo._on_step_chosen(redo._content._targets[-1])
    qtbot.waitUntil(lambda: history.worker is None)
    assert history.index() == 4
    assert server.requests[0]["target_action_id"] == "2"


def test_lost_history_reply_reuses_encrypted_pending_request_after_reopen(qtbot, tmp_path):
    server = HistoryServer()
    window, history = _window(qtbot, tmp_path, server)
    server.lose_reply = True
    history.setIndex(3)
    qtbot.waitUntil(lambda: bool(history.pending) and history.worker is None)
    original = deepcopy(history.pending)
    history.timer.stop()
    history.reset()
    window._v2_cloud_transport_epoch = 2
    history.refresh()
    qtbot.waitUntil(lambda: history.worker is None and history.identity is not None)
    assert history.pending == original
    history.undo()
    qtbot.waitUntil(lambda: history.worker is None)
    assert len(server.receipts) == 1
    assert server.requests == [original, original]
    assert history.pending is None and history.index() == 3
    assert PendingHistoryStore(tmp_path).read(("org", "alice")) is None
    assert PendingHistoryStore(tmp_path).read(("org", "bob")) is None
    assert original["idempotency_key"].encode() not in PendingHistoryStore(tmp_path).path.read_bytes()


def test_old_account_ack_cannot_populate_new_account_and_text_undo_stays_local(qtbot, tmp_path):
    server = HistoryServer()
    window, history = _window(qtbot, tmp_path, server)
    server.release.clear()
    history.setIndex(3)
    history.reset()
    window._v2_cloud_account_id = "bob"
    window._v2_cloud_transport_epoch = 2
    server.release.set()
    qtbot.waitUntil(lambda: history.worker is None)
    assert history.identity is None and history.index() == 0
    assert not window.refreshes
    editor = QLineEdit(window)
    window.show()
    editor.show()
    window.activateWindow()
    editor.setFocus()
    qtbot.waitUntil(editor.hasFocus)
    qtbot.keyClicks(editor, "draft text")
    assert editor.text() == "draft text"
    history.undo()
    assert editor.text() == ""
    assert len(server.requests) <= 1


def test_history_protocol_rejects_unbounded_or_duplicate_actions():
    value = _history()
    value["redo"] = [value["undo"][0]]
    with pytest.raises(ValueError, match="identity"):
        verified_history(value)
    value["redo"] = value["undo"] * 3
    with pytest.raises(ValueError, match="bound"):
        verified_history(value)


def test_two_windows_preserve_the_first_unknown_request_and_conditionally_clear(qtbot, tmp_path):
    server = HistoryServer()
    _, first = _window(qtbot, tmp_path, server)
    _, second = _window(qtbot, tmp_path, server)
    server.lose_reply = True
    first.setIndex(3)
    qtbot.waitUntil(lambda: first.worker is None and bool(first.pending))
    first.timer.stop()
    original = deepcopy(first.pending)
    second.setIndex(2)  # This menu still describes the pre-move history.
    qtbot.waitUntil(lambda: second.worker is None)
    assert second.pending == original
    assert len(server.requests) == 1
    store = PendingHistoryStore(tmp_path)
    wrong = dict(original, idempotency_key="another-window")
    assert not store.clear(("org", "alice"), wrong)
    assert store.read(("org", "alice")) == original
    second.undo()
    qtbot.waitUntil(lambda: second.worker is None)
    assert server.requests == [original, original]
    assert len(server.receipts) == 1 and store.read(("org", "alice")) is None
    # An old completion cannot erase a new reservation after the first cleared.
    assert store.claim(("org", "alice"), wrong) == wrong
    assert not store.clear(("org", "alice"), original)
    assert store.read(("org", "alice")) == wrong
    first.reset()
    second.reset()


def test_dispatch_checks_shared_pending_before_initial_history_load(qtbot, tmp_path):
    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    server = HistoryServer()
    window, history = _window(qtbot, tmp_path, server)
    history.reset()
    window._v2_undo_stack = history
    window._v2_cloud_runtime_instance = lambda: server
    pending = {"direction": "undo", "target_action_id": "4", "expected_revision": 4,
               "idempotency_key": "unknown-before-reopen"}
    PendingHistoryStore(tmp_path).claim(("org", "alice"), pending)
    assert history.identity is None and history.pending is None
    assert not CloudAuthorityMixin._v2_dispatch_authoritative_mutation(window, object())
    assert history.pending == pending
    assert not window.__dict__.get("_v2_cloud_mutation_queue")
    history.reset()


@pytest.mark.parametrize("status", [404, 409, 413])
def test_definitively_rejected_history_request_does_not_block_future_edits(qtbot, tmp_path, status):
    server = HistoryServer()
    window, history = _window(qtbot, tmp_path, server)

    def rejected(_request, *, expected_user_id=""):
        assert expected_user_id == "alice"
        error = RuntimeError("selected record cannot be restored")
        error.status_code = status
        error.code = "entity_not_found" if status == 404 else "edit_history_capacity" if status == 413 else "edit_history_conflict"
        raise error

    server.move_edit_history = rejected
    history.setIndex(3)
    qtbot.waitUntil(lambda: history.pending is None and history.worker is None)
    assert history.index() == 4 and not window.refreshes
    assert PendingHistoryStore(tmp_path).read(("org", "alice")) is None
    if status == 413:
        from costflow.services.i18n import t

        assert window.lbl_table_hint.text() == t("undo_history.capacity")


def test_http_revision_conflict_clears_pending_forward_edit(tmp_path):
    from costflow.services.cloud_runtime import (
        CloudRuntimeConflictError,
        HttpxCloudRuntimeAdapter,
        MutationCommand,
    )
    from costflow.services.pending_edit import pending_edit_request, submit_pending_edit

    class RejectedRuntime:
        def submit_mutation(self, command, *, expected_user_id):
            raise HttpxCloudRuntimeAdapter._error_from_response(409, {
                "code": "revision_conflict", "message": "newer edit exists", "current_revision": 3,
            })

    command = MutationCommand(operation="upsert", entity_type="project_profile", entity_id="project-1",
        field_key="summary_cost_owner", expected_revision="1", revision_scope="row",
        payload={"field_key": "cost_owner", "new_value": "Owner"}, idempotency_key="edit", client_mutation_id="edit")
    store = PendingHistoryStore(tmp_path)
    identity = ("org", "alice")
    with pytest.raises(CloudRuntimeConflictError):
        submit_pending_edit(RejectedRuntime(), pending_edit_request((command,)), store, identity)
    assert store.read(identity) is None


def test_history_http_boundary_sends_session_and_retry_identity(tmp_path):
    import httpx

    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
    )

    requests = []
    original = {"direction": "undo", "target_action_id": "4", "expected_revision": 4, "idempotency_key": "history-request"}

    def handle(request):
        requests.append(request)
        history = _history()
        if request.method == "POST":
            assert json.loads(request.content) == original
            history["revision"] = 5
            return httpx.Response(200, json={"direction": "undo", "history": history})
        return httpx.Response(200, json=history)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://history.invalid", token_provider=lambda: "test-token",
        session_id_provider=lambda: "test-session",
        session_registrar=lambda: SessionReady(user_id="alice", session_id="test-session", active=True),
        client=client,
    )
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "history-runtime.sqlite"))
    assert runtime.get_edit_history()["revision"] == 4
    assert runtime.move_edit_history(original)["history"]["revision"] == 5
    assert [request.url.path for request in requests] == ["/edit-history", "/edit-history/move"]
    assert all(request.headers.get("X-CostFlow-Actor-Session-Id") == "test-session" for request in requests)
    assert all(request.headers.get("X-CostFlow-Client-Version") for request in requests)
    assert requests[-1].headers["Idempotency-Key"] == "history-request"
    client.close()
