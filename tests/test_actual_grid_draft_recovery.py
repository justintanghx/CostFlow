from dataclasses import replace
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt

from business_api.runtime_snapshots import (
    _cost_summary_mutations,
    _project_info_mutations,
)
from costflow.app.controllers.cloud_authority import (
    _cloud_scope_identity,
)
from costflow.app.controllers.edit_history import PersonalEditHistory
from costflow.services.cloud_runtime import CloudScope, MutationCommand
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.pending_edit import pending_edit_request
from costflow.services.queued_edits import draft_record
from costflow.views.grid_columns import ViewMode
from tests.test_cost_code_pending_edit_guard import PENDING, _legacy_row
from tests.test_personal_edit_history_ui import HistoryServer


@pytest.mark.parametrize(
    "view,field",
    [
        ("cost_code", PENDING),
        ("cost_summary", "summary_cost_owner"),
        ("cost_summary", "summary_latest_progress"),
        ("project_info", "project_info_cost_owner"),
        ("project_info", "project_info_latest_progress"),
    ],
)
def test_actual_metadata_missing_permission_list_requires_grid_fallback(
    loaded_window, qapp, tmp_path, view, field
):
    w = loaded_window
    mode = ViewMode(view)
    scope = CloudScope("alice", "org", "project-a", view)
    if view == "cost_code":
        source = _legacy_row(2)
        row_id = source["row_key"]
    else:
        builder = (
            _cost_summary_mutations
            if view == "cost_summary"
            else _project_info_mutations
        )
        descriptor = builder("project-a", {"profile_revision": 7}, {}, {}, 7)[field]
        source = {
            "row_key": "project-a",
            "row_revision": "7",
            "editable_fields": [field],
            "field_mutations": {field: descriptor},
            "values": {field: "old"},
            "level": 0,
            "is_group": False,
        }
        row_id = "project-a"
    snapshot = SimpleNamespace(
        rows=(source,), revision="7", scope=scope, presentation={}, payload={}
    )
    w._v2_view_mode = mode
    rows, flat, metadata = w._v2_cloud_grid_rows_with_metadata(snapshot, mode)
    assert (
        "editable_fields" not in metadata[row_id]
    )  # actual production adapter, not hand-built metadata
    grid = w._v2_dyn_grid
    grid.set_view_mode(mode)
    grid.set_rows(rows)
    model = grid.grid_model()
    column = next(i for i, c in enumerate(model.columns()) if c.key == field)
    w._v2_cloud_snapshot = snapshot
    w._v2_cloud_row_metadata = metadata
    w._v2_cloud_org_id = "org"
    w._v2_cloud_account_id = "alice"
    w._v2_cloud_project_id = "project-a"
    server = HistoryServer()
    server.get_mutation_receipt = lambda *a, **k: {"state": "unknown", "results": ()}
    w._v2_cloud_runtime = server
    store = PendingHistoryStore(tmp_path)
    h = PersonalEditHistory(w, store=store)
    w._v2_undo_stack = h
    desc = metadata[row_id]["field_mutations"][field]
    command = MutationCommand(
        operation=desc["operation"],
        entity_type=desc["entity_type"],
        entity_id=desc["entity_id"],
        field_key=desc["field_key"],
        revision_scope=desc.get("revision_scope", "row"),
        expected_revision="7",
        payload={**desc["payload"], "new_value": "new"},
        idempotency_key="new-draft",
        client_mutation_id="new-draft",
    )
    original = replace(
        command,
        idempotency_key="old-request",
        client_mutation_id="old-request",
        payload={**command.payload, "new_value": "old"},
    )
    old = pending_edit_request((original,))
    store.claim(("org", "alice"), old)
    context = {
        "row_id": row_id,
        "field_key": field,
        "proposed_value": "new",
        "old_value": "old",
        "scope_identity": _cloud_scope_identity(scope),
        "waiting_for_receipt": True,
        "never_submitted": True,
    }
    store.save_draft(
        ("org", "alice"),
        draft_record({"command": command, "context": context}, "queued"),
    )
    w._v2_update_cloud_grid_editability()
    assert (
        model.flags(model.index(model.row_for_id(row_id), column))
        & Qt.ItemFlag.ItemIsEditable
    )
    w._v2_restore_waiting_edit_drafts()
    assert (
        len(w._v2_cloud_mutation_queue) == 1
        and w._v2_cloud_mutation_queue[0]["command"] == command
    )
    assert server.requests == [] and store.read_all(("org", "alice")) == (old,)
    w._v2_cloud_mutation_queue = []
    model.rows()[model.row_for_id(row_id)].readonly_override = {field}
    w._v2_update_cloud_grid_editability()
    w._v2_restore_waiting_edit_drafts()
    assert not w._v2_cloud_mutation_queue and store.drafts(("org", "alice"))
    h.timer.stop()
