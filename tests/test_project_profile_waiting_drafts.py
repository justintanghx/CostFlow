from dataclasses import replace
from types import MethodType, SimpleNamespace

import pytest

from business_api.runtime_snapshots import (
    _cost_summary_mutations,
    _project_info_mutations,
)
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin as M
from costflow.services.cloud_runtime import MutationCommand, MutationResult
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.pending_edit import (
    pending_edit_request,
    pending_requests_conflict,
)
from costflow.services.queued_edits import draft_record
from costflow.services.waiting_draft_recovery import (
    recover_waiting_drafts,
    waiting_draft_supported,
)
from tests.test_personal_edit_history_ui import HistoryServer, _window


def intent(view="cost_summary", field="cost_owner", value="new"):
    column = ("summary_" if view == "cost_summary" else "project_info_") + field
    build = (
        _cost_summary_mutations if view == "cost_summary" else _project_info_mutations
    )
    descriptor = build("project-a", {"profile_revision": 7}, {}, {}, 7)[column]
    c = MutationCommand(
        operation=descriptor["operation"],
        entity_type=descriptor["entity_type"],
        entity_id=descriptor["entity_id"],
        field_key=descriptor["field_key"],
        revision_scope=descriptor["revision_scope"],
        expected_revision="7",
        payload={**descriptor["payload"], "new_value": value},
        idempotency_key="new",
        client_mutation_id="new",
    )
    ctx = {
        "row_id": "r",
        "field_key": column,
        "proposed_value": value,
        "old_value": "old",
        "scope_identity": ("alice", "org", "project-a", view, ("project-a",)),
        "waiting_for_receipt": True,
        "never_submitted": True,
    }
    meta = {"r": {"editable_fields": [column], "field_mutations": {column: descriptor}}}
    return c, ctx, meta


@pytest.mark.parametrize("view", ["cost_summary", "project_info"])
@pytest.mark.parametrize("field", ["cost_owner", "latest_progress"])
def test_real_descriptor_acceptance_and_restart_match(view, field):
    c, ctx, meta = intent(view, field)
    assert waiting_draft_supported(c, ctx)
    record = draft_record({"command": c, "context": ctx}, "queued")
    recovered = recover_waiting_drafts([record], ctx["scope_identity"], meta, set())
    assert len(recovered) == 1 and recovered[0]["command"] == c


@pytest.mark.parametrize(
    "change",
    [
        "field",
        "view",
        "operation",
        "entity",
        "revision_scope",
        "extra_payload",
        "value_object",
        "value_number",
        "restore",
        "master",
    ],
)
def test_protocol_does_not_generalize_profile_allowlist(change):
    c, ctx, meta = intent()
    if change == "field":
        c = replace(
            c,
            field_key="project_name",
            payload={"field_key": "project_name", "new_value": "renamed"},
        )
    if change == "view":
        ctx["scope_identity"] = ("alice", "org", "project-a", "flow", ("project-a",))
    if change == "operation":
        c = replace(c, operation="delete")
    if change == "entity":
        c = replace(c, entity_id="")
    if change == "revision_scope":
        c = replace(c, revision_scope="field")
    if change == "extra_payload":
        c = replace(c, payload={**c.payload, "project_id": "other"})
    if change == "value_object":
        c = replace(c, payload={**c.payload, "new_value": {"bad": True}})
    if change == "value_number":
        c = replace(c, payload={**c.payload, "new_value": 42})
    if change == "restore":
        c = replace(c, payload={**c.payload, "restore_auto": True})
    if change == "master":
        c = replace(c, entity_type="project_master")
    assert not waiting_draft_supported(c, ctx)


def test_project_wide_conflict_is_not_narrowed_to_field():
    old, _, _ = intent(field="cost_owner")
    new, _, _ = intent(field="latest_progress")
    new = replace(new, idempotency_key="next", client_mutation_id="next")
    assert pending_requests_conflict(
        pending_edit_request((old,)), pending_edit_request((new,))
    )
    alias = replace(new, entity_id="legacy-project")
    assert pending_requests_conflict(
        pending_edit_request((old,)),
        pending_edit_request((alias,)),
        project_aliases={"legacy-project": "project-a"},
    )
    assert alias.entity_id == "legacy-project"


def surface(qtbot, tmp_path):
    new, ctx, meta = intent()
    old = replace(
        new,
        idempotency_key="original",
        client_mutation_id="original",
        payload={**new.payload, "new_value": "old"},
    )
    store = PendingHistoryStore(tmp_path)
    request = pending_edit_request((old,))
    store.claim(("org", "alice"), request)
    server = HistoryServer()
    server.get_mutation_receipt = lambda *a, **k: {"state": "unknown", "results": ()}
    w, h = _window(qtbot, tmp_path, server)
    w._v2_undo_stack = h
    w._v2_cloud_runtime_instance = lambda: server
    for name in (
        "_v2_start_next_authoritative_mutation",
        "_v2_update_cloud_mutation_pending_hint",
        "_v2_rebase_queued_entity_mutations",
    ):
        setattr(w, name, MethodType(getattr(M, name), w))

    def send(c=new, context=ctx):
        w._v2_cloud_mutation_context = dict(context)
        return M._v2_dispatch_authoritative_mutation(w, c)

    return w, h, store, server, request, send, new, ctx, meta


def test_profile_unknown_accepts_durable_new_value_without_replay(qtbot, tmp_path):
    w, h, store, server, original, send, c, ctx, meta = surface(qtbot, tmp_path)
    assert send()
    later = replace(
        c,
        idempotency_key="later",
        client_mutation_id="later",
        payload={**c.payload, "new_value": "latest"},
    )
    assert send(later, {**ctx, "proposed_value": "latest"})
    assert store.read_all(("org", "alice")) == (original,)
    records = PendingHistoryStore(tmp_path).drafts(("org", "alice"))
    assert (
        len(records) == 1
        and records[0]["commands"][0]["payload"]["new_value"] == "latest"
    )
    assert (
        recover_waiting_drafts(records, ctx["scope_identity"], meta, set())[0][
            "command"
        ]
        == later
    )
    assert not server.requests and not w.__dict__.get("_v2_cloud_active_mutation")
    meta["r"]["editable_fields"] = []
    assert recover_waiting_drafts(records, ctx["scope_identity"], meta, set()) == []


@pytest.mark.parametrize("next_field", ["cost_owner", "latest_progress"])
def test_profile_confirmation_sends_only_new_with_persisted_revision(qtbot, tmp_path, next_field):
    w, h, store, server, original, send, c, ctx, meta = surface(qtbot, tmp_path)
    successor, successor_context, _ = intent(field=next_field)
    assert send(successor, successor_context)
    workers = []
    writes = []
    errors = []
    w._v2_retain_cloud_worker = workers.append
    server.ensure_session_ready = lambda: SimpleNamespace(active=True)

    def submit(command, **kwargs):
        saved = store.drafts(("org", "alice"))[0]
        assert (
            saved["status"] == "inflight"
            and saved["commands"][0]["expected_revision"] == "8"
        )
        writes.append(command)
        return MutationResult(
            revision="9", content_hash="new", event_sequence=9, payload={}
        )

    server.submit_mutation = submit

    def completed(generation, result):
        entry = M._v2_take_active_mutation(w, generation)
        w._v2_save_edit_draft(entry, "accepted", remove=True)

    w._v2_on_authoritative_mutation_completed = completed
    w._v2_on_authoritative_mutation_failed = lambda generation, error: errors.append(
        error
    )
    server.get_mutation_receipt = lambda *a, **k: {
        "state": "committed",
        "results": (
            MutationResult(
                revision="8", content_hash="old", event_sequence=8, payload={}
            ),
        ),
    }
    h.refresh()
    qtbot.waitUntil(
        lambda: len(writes) == 1 and not w.__dict__.get("_v2_cloud_active_mutation")
    )
    for worker in workers:
        assert worker.wait(2000)
    assert (
        not errors
        and writes[0].idempotency_key == "new"
        and writes[0].expected_revision == "8"
    )
    assert (
        store.read_all(("org", "alice")) == () and store.drafts(("org", "alice")) == []
    )
