"""One bounded transport, multiple independent local proposals."""

import copy
import time

from PyQt6.QtCore import Qt
from test_cloud_view_authority import _pending_leaf_edit_window, _wait_until


def test_idle_queue_does_not_scan_the_full_grid():
    from types import SimpleNamespace

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    def unexpected_scan():
        raise AssertionError("idle proposal handling walked the full grid")

    model = SimpleNamespace(rows=unexpected_scan, columns=lambda: [])
    window = SimpleNamespace(_v2_dyn_grid=SimpleNamespace(grid_model=lambda: model),
                             _v2_leaf_edit_binding=lambda: ("current",))
    assert CloudAuthorityMixin._v2_busy_automatic_sibling_cells(window, model) == set()
    CloudAuthorityMixin._v2_overlay_queued_edit_values(window)


def test_input_continues_while_one_http_request_is_waiting(loaded_window, qapp):
    window = loaded_window
    runtime, _scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    verified = copy.deepcopy(window._v2_cloud_snapshot.payload)
    runtime.release.clear()
    try:
        assert model.setData(cell("leaf-a", "remark"), "first")
        assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
        assert model.flags(cell("leaf-b", "remark")) & Qt.ItemFlag.ItemIsEditable
        assert not model.flags(cell("leaf-a-sibling", "remark")) & Qt.ItemFlag.ItemIsEditable
        started = time.monotonic()
        assert model.setData(cell("leaf-b", "remark"), "second")
        assert model.setData(cell("leaf-b", "remark"), "latest")
        assert time.monotonic() - started < .25
        assert len(window._v2_cloud_mutation_queue) == 1
        assert len(runtime.mutations) == 1
        window._v2_overlay_leaf_edit_values()
        assert model.data(cell("leaf-b", "remark")) == "latest"
        runtime.release.set()
        wait_pending()
        assert [item.payload["new_value"] for item in runtime.mutations] == ["first", "latest"]
        assert [item.expected_revision for item in runtime.mutations] == ["1", "1"]
        assert window._v2_cloud_snapshot.payload == verified
    finally:
        runtime.release.set()


def test_cancelling_unsent_input_does_not_cancel_or_repeat_inflight_request(loaded_window, qapp):
    from costflow.services.queued_edits import draft_record

    window = loaded_window
    runtime, _scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    runtime.release.clear()
    try:
        assert model.setData(cell("leaf-a", "remark"), "first")
        assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
        assert model.setData(cell("leaf-b", "remark"), "cancel me")
        # A presentation row id may be reused after switching a view. Only the
        # server mutation identity may select the cancellation/overlay target.
        window._v2_cloud_mutation_queue[0]["context"]["row_id"] = "leaf-a"
        window._v2_overlay_queued_edit_values()
        assert model.data(cell("leaf-a", "remark")) == "first"
        assert model.data(cell("leaf-b", "remark")) == "cancel me"
        draft_id = draft_record(window._v2_cloud_mutation_queue[0], "queued")["id"]
        assert window._v2_cancel_queued_edit(draft_id)
        assert not window._v2_cloud_mutation_queue
        assert model.data(cell("leaf-b", "remark")) == ""
        runtime.release.set()
        wait_pending()
        assert len(runtime.mutations) == 1
    finally:
        runtime.release.set()


def test_same_leaf_queue_rebases_and_old_ack_cannot_replace_latest_input(loaded_window, qapp):
    window = loaded_window
    runtime, _scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    runtime.release.clear()
    try:
        assert model.setData(cell("leaf-a", "remark"), "one")
        assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
        assert model.setData(cell("leaf-a", "remark"), "two")
        assert model.setData(cell("leaf-a", "remark"), "three")
        assert len(window._v2_cloud_mutation_queue) == 1
        seen = []
        model.dataChanged.connect(lambda *_args: seen.append(model.data(cell("leaf-a", "remark"))))
        runtime.release.set()
        wait_pending()
        assert [item.expected_revision for item in runtime.mutations] == ["1", "2"]
        assert model.data(cell("leaf-a", "remark")) == "three"
        assert "one" not in seen and "two" not in seen
    finally:
        runtime.release.set()


def test_remark_queue_fences_unconfirmed_owner_history(loaded_window, qapp):
    from costflow.services.cloud_runtime import ChangeEvent, canonical_content_hash

    window = loaded_window
    runtime, scope, model, cell, _wait_pending = _pending_leaf_edit_window(window, qapp)
    runtime.release.clear()
    try:
        assert model.setData(cell("leaf-a", "remark"), "first")
        assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
        window._v2_cloud_change_scope = scope
        history = {"revision": 1}
        window._v2_on_cloud_scope_changed(
            window._v2_cloud_change_generation, scope,
            ChangeEvent(sequence=7, scope=scope, revision="1",
                        content_hash=canonical_content_hash(history),
                        event_type="business-change", payload=history, actor_id="acct",
                        operation_id="own-operation", entity_type="edit_history",
                        entity_id="acct", field_key=""),
        )
        assert not model.setData(cell("leaf-b", "remark"), "unconfirmed other leaf")
        assert not model.setData(cell("leaf-a", "remark"), "unconfirmed own leaf")
        assert not window._v2_cloud_mutation_queue
    finally:
        runtime.release.set()
