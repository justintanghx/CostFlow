"""Real window/worker completion distinguishes rejected and unknown edits."""

from threading import Event

import httpx
import pytest
from PyQt6.QtCore import Qt

from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, MutationCommand, SessionReady
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.pending_edit import pending_edit_request
from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import _editable_flow_envelope, _Runtime, _Scope, _wait_until


@pytest.mark.parametrize("status", [400, 500])
def test_http_failure_reaches_window_terminal_and_preserves_correct_write_fence(
    loaded_window, qapp, tmp_path, status,
):
    window = loaded_window
    scope = _Scope("alice", "org", "project-a", "flow")
    started, release = Event(), Event()
    messages = []

    def handle(message):
        assert message.url.path == "/mutations"
        assert message.headers["X-CostFlow-Expected-User-Id"] == "alice"
        messages.append(message)
        if len(messages) == 1:
            started.set()
            assert release.wait(5), "test did not release its first response"
            return httpx.Response(status, json={"code": "mutation_rejected", "diagnostics_id": "test-rejection"})
        return httpx.Response(200, json={"revision": "field-r2", "content_hash": "hash-r2",
                                        "event_sequence": 8, "payload": {}})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    adapter = HttpxCloudRuntimeAdapter(
        base_url="https://synthetic.invalid", token_provider=lambda: "synthetic",
        session_id_provider=lambda: "session", session_registrar=lambda: SessionReady("alice", "session", True),
        client=client,
    )

    class Runtime(_Runtime):
        def get_edit_history(self, *, expected_user_id=""):
            return {"revision": 0, "undo": [], "redo": []}

        def get_mutation_receipt(self, request, *, expected_user_id=""):
            return {"state": "unknown", "results": ()}

        def submit_mutation(self, command, *, expected_user_id=""):
            self.mutations.append(command)
            return adapter.submit_mutation(command, expected_user_id=expected_user_id)

    runtime = Runtime({"flow": _editable_flow_envelope(scope)})
    window._v2_flow_group_by_cost_code = False

    def open_project(project):
        current = _Scope("alice", "org", project, "flow")
        runtime.envelopes["flow"] = _editable_flow_envelope(current)
        window._v2_configure_cloud_runtime(
            runtime, account_id="alice", org_id="org", project_id=project,
            authorized_project_ids=("project-a", "project-b"), scope_factory=_Scope,
            mutation_factory=MutationCommand,
        )
        window._v2_view_mode = ViewMode.FLOW
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                           and window._v2_cloud_loading_scope is None)
        model = window._v2_dyn_grid.grid_model()
        column = next(i for i, value in enumerate(model.columns()) if value.key == "project_name")
        row = next(i for i, value in enumerate(model.rows()) if value.row_id == "flow-1")
        return model, model.index(row, column)

    try:
        model, index = open_project("project-a")
        assert model.flags(index) & Qt.ItemFlag.ItemIsEditable
        assert model.setData(index, "Attempted edit")
        assert _wait_until(qapp, started.is_set)
        assert window._v2_cloud_mutation_worker is not None
        assert window._v2_cloud_active_mutation is not None
        assert model._pending_leaf_edit_busy
        original = pending_edit_request((runtime.mutations[0],))
        store = PendingHistoryStore(tmp_path)
        assert store.read_all(("org", "alice")) == (original,)
        release.set()
        assert _wait_until(qapp, lambda: window._v2_cloud_active_mutation is None
                           and window._v2_cloud_mutation_worker is None)
        history = window._v2_undo_stack
        record, = store.drafts(("org", "alice"))
        if status == 500:
            assert record["status"] == "uncertain"
            assert "rejection" not in record
            assert store.read_all(("org", "alice")) == (original,)
            assert window._v2_cloud_pending_retry_entry["command"] == runtime.mutations[0]
            assert history.blocks_command(runtime.mutations[0])
            assert not window._v2_dispatch_authoritative_mutation(runtime.mutations[0])
            assert len(messages) == 1
            return

        assert record["status"] == "failed" and record["rejection"]["status_code"] == 400
        assert record["pending_request"] == original
        assert store.read_all(("org", "alice")) == ()
        assert not history.blocks_command(runtime.mutations[0])
        assert not window.__dict__.get("_v2_cloud_pending_retry_entry")
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
        assert not model._pending_leaf_edit_busy
        assert model.flags(index) & Qt.ItemFlag.ItemIsEditable
        assert window.lbl_table_hint.text()
        assert window._v2_cloud_last_mutation_error

        model, index = open_project("project-b")
        assert model.flags(index) & Qt.ItemFlag.ItemIsEditable
        assert model.setData(index, "Other project edit")
        assert _wait_until(qapp, lambda: len(messages) == 2
                           and window._v2_cloud_active_mutation is None
                           and window._v2_cloud_mutation_worker is None)
        assert runtime.mutations[1].payload["new_value"] == "Other project edit"
        assert runtime.mutations[1].idempotency_key != runtime.mutations[0].idempotency_key
        assert not window._v2_cloud_last_mutation_error
        assert store.read_all(("org", "alice")) == ()
        assert store.drafts(("org", "alice")) == [record]
    finally:
        release.set()
        assert _wait_until(qapp, lambda: window.__dict__.get("_v2_cloud_mutation_worker") is None)
        client.close()
