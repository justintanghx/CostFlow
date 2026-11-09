"""Unknown writes keep their original project fence without locking other projects."""

from types import MethodType

import pytest

from costflow.app.controllers.cloud_authority import (
    CloudAuthorityMixin,
    _project_owner_history_pending,
)
from costflow.services.cloud_runtime import MutationCommand
from costflow.services.pending_edit import pending_edit_request
from costflow.views.grid_columns import ViewMode
from tests.test_personal_edit_history_ui import HistoryServer, _window


def _pending(project="project-a"):
    return pending_edit_request((MutationCommand(
        operation="upsert", entity_type="cost_code_override", entity_id=f"{project}:01-01-0001:unincurred",
        field_key="subject_unincurred_dynamic_cost", expected_revision="0", revision_scope="row",
        payload={"project_id": project, "cost_code": "01-01-0001", "cost_code_level": 3,
                 "field_key": "unincurred", "new_value": "0"},
        idempotency_key="original-unknown", client_mutation_id="original-unknown",
    ),))


def _setup(qtbot, tmp_path, monkeypatch, request):
    window, history = _window(qtbot, tmp_path, HistoryServer())
    window._v2_undo_stack = history
    window._v2_cloud_project_owner_context = ("alice", "org", 1)
    window._v2_cloud_project_owner_aliases = {"legacy-a": "project-a"}
    window._v2_cloud_project_owner_binding = "new-binding"
    window._v2_cloud_active_owner_binding = "old-binding"
    window._v2_cloud_project_id = "project-b"
    window._v2_discard_authoritative_candidate = lambda mode: None
    window._v2_resume_project_owner_scope = lambda: None
    window._v2_follow_project_owner_scope = MethodType(CloudAuthorityMixin._v2_follow_project_owner_scope, window)
    history.store.claim(("org", "alice"), request)
    monkeypatch.setattr(history, "request_refresh", lambda: None)
    return window, history


def test_unknown_project_does_not_fence_unrelated_project_or_rebind_original(qtbot, tmp_path, monkeypatch):
    request = _pending()
    window, history = _setup(qtbot, tmp_path, monkeypatch, request)
    original = history.store.path.read_bytes()
    assert window._v2_follow_project_owner_scope(ViewMode.COST_CODE) is False
    assert not window._v2_cloud_project_owner_waiting_history
    assert window._v2_cloud_active_owner_binding == "new-binding"
    assert history.store.read_all(("org", "alice")) == (request,)
    assert history.store.path.read_bytes() == original
    # Returning may read, but a conflicting write remains protected.
    window._v2_cloud_project_id = "project-a"
    assert window._v2_follow_project_owner_scope(ViewMode.COST_CODE) is False
    assert not _project_owner_history_pending(window)
    assert history.blocks_command(_new_command(request))
    assert history.store.read_all(("org", "alice")) == (request,)


@pytest.mark.parametrize("project,selected", [("__org__", ()), ("__org__", ("project-a", "project-b"))])
def test_scope_containing_unknown_project_reads_but_target_remains_protected(qtbot, tmp_path, monkeypatch, project, selected):
    window, history = _setup(qtbot, tmp_path, monkeypatch, _pending())
    window._v2_cloud_project_id = project
    window._v2_cloud_selected_project_ids = selected
    assert window._v2_follow_project_owner_scope(ViewMode.COST_CODE) is False
    assert not _project_owner_history_pending(window)
    assert window._v2_cloud_active_owner_binding == "new-binding"
    assert history.blocks_command(_new_command(_pending()))


@pytest.mark.parametrize("project,selected", [
    ("project-a", ()),
    ("__org__", ("project-a", "project-b")),
])
def test_canonical_scope_reads_but_legacy_alias_target_remains_fenced(
    qtbot, tmp_path, monkeypatch, project, selected,
):
    request = _pending("legacy-a")
    window, history = _setup(qtbot, tmp_path, monkeypatch, request)
    window._v2_cloud_project_id = project
    window._v2_cloud_selected_project_ids = selected
    original = history.store.path.read_bytes()

    window._v2_follow_project_owner_scope(ViewMode.COST_CODE)

    assert not _project_owner_history_pending(window)
    assert window._v2_cloud_active_owner_binding == "new-binding"
    assert history.blocks_command(_new_command(_pending("project-a")))
    assert history.store.read_all(("org", "alice")) == (request,)
    assert history.store.path.read_bytes() == original


@pytest.mark.parametrize("kind", ["history", "unscoped", "store_failure"])
def test_unprovable_or_history_scope_cannot_unlock_another_project(qtbot, tmp_path, monkeypatch, kind):
    request = _pending("") if kind == "unscoped" else _pending()
    if kind == "history":
        request = {"direction": "undo", "target_action_id": "action", "expected_revision": 1,
                   "idempotency_key": "history-unknown"}
    window, history = _setup(qtbot, tmp_path, monkeypatch, request)
    if kind == "store_failure":
        monkeypatch.setattr(history.store, "read_all", lambda identity: (_ for _ in ()).throw(OSError("unreadable")))
    window._v2_follow_project_owner_scope(ViewMode.COST_CODE)
    assert window._v2_cloud_project_owner_waiting_history
    assert window._v2_cloud_active_owner_binding == "old-binding"


@pytest.mark.parametrize("busy", ["active", "queue", "worker", "retained"])
def test_verified_alias_still_waits_for_live_or_unsent_edit(qtbot, tmp_path, monkeypatch, busy):
    from types import SimpleNamespace
    request = _pending("legacy-a")
    window, history = _setup(qtbot, tmp_path, monkeypatch, request)
    window._v2_cloud_project_id = "legacy-a"
    window._nav_cloud_project_catalog = {"project-a": {}}
    calls = []
    window._v2_set_cloud_project_scope = calls.append
    if busy == "active":
        window._v2_cloud_active_mutation = {"command": "still-running"}
    elif busy == "queue":
        window._v2_cloud_mutation_queue = ["not-sent"]
    elif busy == "worker":
        window._v2_cloud_mutation_worker = SimpleNamespace(isRunning=lambda: True)
    else:
        window._v2_cloud_mutation_context = {"retain_leaf_input": True}
    before = history.store.path.read_bytes()
    assert window._v2_follow_project_owner_scope(ViewMode.FLOW)
    assert calls == []
    assert window._v2_cloud_project_id == "legacy-a"
    assert window._v2_cloud_active_owner_binding == "old-binding"
    assert history.store.read_all(("org", "alice")) == (request,)
    assert history.store.path.read_bytes() == before


@pytest.mark.parametrize("kind", ["history", "unscoped", "store_failure"])
def test_verified_catalog_does_not_unlock_unprovable_or_history_alias(qtbot, tmp_path, monkeypatch, kind):
    request = _pending("") if kind == "unscoped" else _pending("legacy-a")
    if kind == "history":
        request = {"direction": "undo", "target_action_id": "action", "expected_revision": 1,
                   "idempotency_key": "history-unknown"}
    window, history = _setup(qtbot, tmp_path, monkeypatch, request)
    window._v2_cloud_project_id = "legacy-a"
    window._nav_cloud_project_catalog = {"project-a": {}}
    calls = []
    window._v2_set_cloud_project_scope = calls.append
    before = history.store.path.read_bytes()
    if kind == "store_failure":
        monkeypatch.setattr(history.store, "read_all", lambda _: (_ for _ in ()).throw(OSError("unreadable")))
    assert window._v2_follow_project_owner_scope(ViewMode.FLOW)
    assert calls == []
    assert window._v2_cloud_project_owner_waiting_history
    assert window._v2_cloud_project_id == "legacy-a"
    assert window._v2_cloud_active_owner_binding == "old-binding"
    assert history.store.path.read_bytes() == before


def _new_command(request):
    from dataclasses import replace

    from costflow.services.pending_edit import edit_commands
    return replace(edit_commands(request)[0], idempotency_key="new-explicit", client_mutation_id="new-explicit")


def test_uncertain_target_fences_only_same_entity_and_keeps_original(qtbot, tmp_path, monkeypatch):
    request = _pending("project-a")
    window, history = _setup(qtbot, tmp_path, monkeypatch, request)
    before = history.store.path.read_bytes()
    assert history.blocks_command(_new_command(request))
    assert not history.blocks_command(_new_command(_pending("project-b")))
    assert history.store.path.read_bytes() == before
    # Atomic reservation is also target-scoped across independent windows.
    incoming = pending_edit_request((_new_command(request),))
    assert history.store.claim(("org", "alice"), incoming) == request
    assert history.store.read_all(("org", "alice")) == (request,)
