from dataclasses import replace
from types import MethodType

import pytest

from costflow.app.controllers.cloud_authority import CloudAuthorityMixin as M
from costflow.services.cloud_runtime import MutationCommand
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.pending_edit import pending_edit_request
from tests.test_personal_edit_history_ui import HistoryServer, _window


def setup(qtbot, tmp_path):
    old = MutationCommand(
        operation="upsert",
        entity_type="cost_code_override",
        entity_id="target-a",
        field_key="subject_unincurred_dynamic_cost",
        expected_revision="1",
        payload={
            "project_id": "project-a",
            "cost_code": "01",
            "field_key": "unincurred",
            "new_value": "old",
        },
        idempotency_key="original",
        client_mutation_id="original",
    )
    store = PendingHistoryStore(tmp_path)
    original = pending_edit_request((old,))
    store.claim(("org", "alice"), original)
    server = HistoryServer()
    server.get_mutation_receipt = lambda *a, **k: {"state": "unknown", "results": ()}
    w, h = _window(qtbot, tmp_path, server)
    w._v2_undo_stack = h
    w._v2_cloud_runtime_instance = lambda: server
    for name in ("_v2_start_next_authoritative_mutation", "_v2_update_cloud_mutation_pending_hint"):
        setattr(w, name, MethodType(getattr(M, name), w))

    def dispatch(value, key):
        c = replace(
            old,
            payload={**old.payload, "new_value": value},
            idempotency_key=key,
            client_mutation_id=key,
        )
        w._v2_cloud_mutation_context = {
            "row_id": "r",
            "field_key": "subject_unincurred_dynamic_cost",
            "proposed_value": value,
            "old_value": "old",
        }
        return M._v2_dispatch_authoritative_mutation(w, c)

    return w, h, store, server, original, dispatch


def test_same_target_saved_coalesced_and_never_sent(qtbot, tmp_path):
    w, h, store, server, original, dispatch = setup(qtbot, tmp_path)
    assert dispatch("new", "new-1")
    assert dispatch("latest", "new-2")
    assert store.read_all(("org", "alice")) == (original,)
    assert len(w._v2_cloud_mutation_queue) == 1
    draft = PendingHistoryStore(tmp_path).drafts(("org", "alice"))
    assert len(draft) == 1 and draft[0]["commands"][0]["payload"]["new_value"] == "latest"
    assert draft[0]["context"]["waiting_for_receipt"] is True
    assert draft[0]["status"] == "queued"
    assert server.requests == []
    assert not w.__dict__.get("_v2_cloud_active_mutation")
    assert "本机" in w.lbl_table_hint.text() or "locally" in w.lbl_table_hint.text()
    assert PendingHistoryStore(tmp_path).drafts(("org", "bob")) == []


def test_unknown_poll_keeps_both_identities(qtbot, tmp_path):
    w, h, store, server, original, dispatch = setup(qtbot, tmp_path)
    assert dispatch("new", "new-1")
    h.refresh()
    qtbot.waitUntil(lambda: h.worker is None)
    assert store.read_all(("org", "alice")) == (original,)
    assert store.drafts(("org", "alice"))[0]["commands"][0]["idempotency_key"] == "new-1"
    assert server.requests == []


def test_confirmation_persists_revision_then_submits_only_new_once(qtbot, tmp_path):
    from types import SimpleNamespace

    from costflow.services.cloud_runtime import MutationResult

    w, h, store, server, original, dispatch = setup(qtbot, tmp_path)
    assert dispatch("new", "new-1")
    w._v2_rebase_queued_entity_mutations = MethodType(M._v2_rebase_queued_entity_mutations, w)
    workers = []
    w._v2_retain_cloud_worker = workers.append
    writes = []
    failures = []
    server.ensure_session_ready = lambda: SimpleNamespace(active=True)

    def submit(command, **kwargs):
        persisted = store.drafts(("org", "alice"))[0]
        assert persisted["commands"][0]["expected_revision"] == "2"
        assert persisted["status"] == "inflight"
        writes.append(command)
        return MutationResult(
            revision="3", content_hash="new", event_sequence=6, payload={"revision": 3}
        )

    server.submit_mutation = submit

    def completed(generation, result):
        entry = M._v2_take_active_mutation(w, generation)
        assert entry is not None
        w._v2_save_edit_draft(entry, "accepted", remove=True)

    w._v2_on_authoritative_mutation_completed = completed
    w._v2_on_authoritative_mutation_failed = lambda generation, error: failures.append(error)
    server.get_mutation_receipt = lambda request, **kwargs: {
        "state": "committed",
        "results": (
            MutationResult(
                revision="2", content_hash="old", event_sequence=5, payload={"revision": 2}
            ),
        ),
    }
    h.refresh()
    qtbot.waitUntil(lambda: len(writes) == 1 and not w.__dict__.get("_v2_cloud_active_mutation"))
    for worker in workers:
        assert worker.wait(2000)
    assert not failures and len(writes) == 1
    assert writes[0].idempotency_key == "new-1" and writes[0].payload["new_value"] == "new"
    assert writes[0].expected_revision == "2"
    assert store.read_all(("org", "alice")) == ()
    assert store.drafts(("org", "alice")) == []


def test_local_save_failure_retains_input_and_sends_nothing(qtbot, tmp_path, monkeypatch):
    w, h, store, server, original, dispatch = setup(qtbot, tmp_path)

    def fail(*a, **k):
        raise OSError("synthetic disk error")

    monkeypatch.setattr(h.store, "save_draft", fail)
    assert not dispatch("new", "new-1")
    assert not w.__dict__.get("_v2_cloud_mutation_queue")
    unsaved = list(w._v2_cloud_unsaved_edits.values())
    assert len(unsaved) == 1 and unsaved[0]["context"]["proposed_value"] == "new"
    assert store.read_all(("org", "alice")) == (original,)
    assert not server.requests


def test_rebase_disk_failure_pauses_without_discarding_old_occ(qtbot, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from costflow.services.pending_edit import edit_commands

    w, h, store, server, original, dispatch = setup(qtbot, tmp_path)
    assert dispatch("new", "new-1")

    def fail(*a, **k):
        raise OSError("synthetic rebase disk failure")

    monkeypatch.setattr(h.store, "save_draft", fail)
    M._v2_rebase_queued_entity_mutations(
        w, {"command": edit_commands(original)[0]}, SimpleNamespace(revision="2")
    )
    queued = w._v2_cloud_mutation_queue[0]
    assert queued["command"].expected_revision == "1"
    assert queued["context"]["local_draft_save_failed"] is True
    assert store.drafts(("org", "alice"))[0]["commands"][0]["expected_revision"] == "1"
    store.clear(("org", "alice"), original)
    M._v2_start_next_authoritative_mutation(w)
    assert not w.__dict__.get("_v2_cloud_active_mutation") and server.requests == []


def test_restart_rehydrates_only_when_current_grid_permits(qtbot, tmp_path):
    from types import SimpleNamespace

    from costflow.views.grid import Grid, GridRow
    from costflow.views.grid_columns import ViewMode

    w, h, store, server, original, dispatch = setup(qtbot, tmp_path)
    assert dispatch("new", "new-1")
    field = "subject_unincurred_dynamic_cost"
    scope = ("alice", "org", "project-a", "cost_code", ("project-a",))
    draft = store.drafts(("org", "alice"))[0]
    draft["context"]["scope_identity"] = scope
    store.save_draft(("org", "alice"), draft)
    w._v2_cloud_mutation_queue = []  # emulate process restart, using freshly reopened journal below
    h.store = PendingHistoryStore(tmp_path)
    w._v2_cloud_snapshot = SimpleNamespace(
        scope=SimpleNamespace(
            account_id="alice",
            org_id="org",
            project_id="project-a",
            view_key="cost_code",
            project_ids=("project-a",),
        )
    )
    command = draft["commands"][0]
    descriptor = {
        key: command[key]
        for key in ("operation", "entity_type", "entity_id", "field_key", "revision_scope")
    }
    descriptor["payload"] = {k: v for k, v in command["payload"].items() if k != "new_value"}
    w._v2_cloud_row_metadata = {
        "r": {"editable_fields": [field], "field_mutations": {field: descriptor}}
    }
    grid = Grid()
    qtbot.addWidget(grid)
    grid.set_view_mode(ViewMode.COST_CODE)
    row = GridRow(
        row_id="r",
        record_id=-1,
        level=0,
        is_group=True,
        cost_code_level=2,
        cells={field: "1"},
        raw_cells={field: 1},
        editable_override={field},
        readonly_override={field},
    )
    grid.set_rows([row])
    w._v2_dyn_grid = grid
    w._v2_overlay_queued_edit_values = lambda: None
    M._v2_restore_waiting_edit_drafts(w)
    assert w._v2_cloud_mutation_queue == [] and store.drafts(("org", "alice"))
    row.readonly_override = set()
    M._v2_restore_waiting_edit_drafts(w)
    assert len(w._v2_cloud_mutation_queue) == 1
    assert w._v2_cloud_mutation_queue[0]["command"].expected_revision == "1"
    M._v2_restore_waiting_edit_drafts(w)
    assert len(w._v2_cloud_mutation_queue) == 1 and server.requests == []


@pytest.mark.parametrize("kind", ["batch", "restore_auto", "leaf", "original_id"])
def test_defer_does_not_expand_recovery_contract(qtbot, tmp_path, kind):
    from costflow.services.pending_edit import edit_commands

    w, h, store, server, original, dispatch = setup(qtbot, tmp_path)
    old = edit_commands(original)[0]
    new = replace(old, idempotency_key="new", client_mutation_id="new")
    w._v2_cloud_mutation_context = {
        "row_id": "r",
        "field_key": old.field_key,
        "proposed_value": "new",
    }
    if kind == "batch":
        new = (new,)
    if kind == "restore_auto":
        new = replace(new, payload={**new.payload, "restore_auto": True})
    if kind == "leaf":
        new = replace(new, entity_type="source_row")
    if kind == "original_id":
        new = old
    # Force the same real unresolved gate; unsupported kinds must not enter our
    # staged-new-intent exception even when the target checker reports pending.
    h.blocks_command = lambda command: True
    h.block_reason = {"code": "pending_request", "message_key": "undo_history.resolve_pending"}
    assert not M._v2_dispatch_authoritative_mutation(w, new)
    assert not w.__dict__.get("_v2_cloud_mutation_queue")
    assert store.read_all(("org", "alice")) == (original,) and server.requests == []
