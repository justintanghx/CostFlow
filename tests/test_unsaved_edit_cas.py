"""A fresh retry identity cannot silently adopt a refreshed cloud base."""
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel

from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.app.controllers.editing import EditingMixin
from costflow.services.cloud_runtime import (
    CloudRuntimeConflictError,
    CloudScope,
    HttpCloudRuntime,
    HttpxCloudRuntimeAdapter,
    MutationCommand,
    SessionReady,
    VerifiedSnapshotStore,
    canonical_content_hash,
)
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.i18n import t
from costflow.services.queued_edits import draft_record
from costflow.views.cloud_revision_conflict_dialog import CloudRevisionConflictDialog
from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode
from costflow.workers.cloud_runtime_worker import CloudMutationWorker
from tests.test_atomic_mutation_worker import _commands
from tests.test_cloud_runtime import _Protector


@pytest.fixture
def failed_input(qapp, tmp_path, monkeypatch):
    from costflow.app.controllers import cloud_authority

    class Surface(CloudAuthorityMixin, EditingMixin):
        _v2_silent_undo = False
        _v2_view_mode = ViewMode.COST_CODE

        def _v2_start_next_authoritative_mutation(self):
            # Only the transport launch is held; Grid/edit/authority/store/queue
            # are real. The test then runs the real worker and HTTP adapter.
            self.queued.extend(self._v2_cloud_mutation_queue)
            self._v2_cloud_mutation_queue = []

    owner = Surface()
    owner.queued = []
    owner._v2_cloud_org_id, owner._v2_cloud_account_id = "org", "account"
    owner._v2_cloud_runtime = object()
    owner._v2_cloud_mutation_factory = MutationCommand
    owner._v2_cloud_snapshot = SimpleNamespace(scope=CloudScope("account", "org", "project", "cost_code"))
    owner.lbl_table_hint = QLabel()
    field = "subject_unincurred_dynamic_cost"
    row = GridRow(row_id="target", record_id=-1, level=0, is_group=True, cost_code_level=2,
                  cells={field: "10"}, raw_cells={field: "10"}, editable_override={field})
    grid = Grid()
    grid.set_view_mode(ViewMode.COST_CODE)
    grid.set_rows([row])
    owner._v2_dyn_grid = grid
    descriptor = dict(operation="upsert", entity_type="cost_code_override", entity_id="target", field_key=field,
                      revision_scope="field", payload={"project_id": "project", "field_key": "unincurred", "cost_code_level": 2})
    metadata = dict(row_revision="1", field_revisions={field: "1"}, field_mutations={field: descriptor})
    owner._v2_cloud_row_metadata = {"target": metadata}
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    old_disk = draft_record({"command": _commands()[0], "context": {}}, "uncertain")
    store.save_draft(("org", "account"), old_disk)
    owner._v2_undo_stack = SimpleNamespace(store=store, blocks_new_edits=lambda: False, pending=None)
    grid.cellEdited.connect(owner._v2_on_cell_edited)
    monkeypatch.setattr(cloud_authority, "log_exception", lambda *args, **kwargs: None)
    model = grid.grid_model()
    index = model.index(0, next(i for i, c in enumerate(model.columns()) if c.key == field))
    before = store.path.read_bytes()
    with sqlite3.connect(store.path) as blocker:
        blocker.execute("begin exclusive")
        assert model.setData(index, "25", Qt.ItemDataRole.EditRole)
    assert not owner.queued and store.path.read_bytes() == before
    original = owner._v2_current_unsaved_edits()[0]
    assert original["command"].expected_revision == "1"
    yield SimpleNamespace(owner=owner, row=row, model=model, index=index, field=field, metadata=metadata,
                          descriptor=descriptor, store=store, original=original, old_disk=old_disk, root=tmp_path)
    grid.close()
    sip.delete(grid)
    sip.delete(owner.lbl_table_hint)
    qapp.processEvents()


@pytest.mark.parametrize("field_revision,row_revision,new_input", [("2", "2", "25"), ("2", "2", "26"), ("1", "2", "25"), ("1", "1", "25")])
def test_local_failure_retry_keeps_original_cas_through_real_worker(failed_input, field_revision, row_revision, new_input):
    f = failed_input
    f.metadata["field_revisions"][f.field] = field_revision
    f.metadata["row_revision"] = row_revision
    f.row.cells[f.field] = f.row.raw_cells[f.field] = "remote-base" if field_revision == "2" else "10"
    f.row.semantic_edit_values[f.field] = f.row.cells[f.field]
    f.owner._v2_overlay_queued_edit_values()
    assert f.row.cells[f.field] == "25" and f.row.semantic_edit_values[f.field] == "10"
    assert f.model.setData(f.index, new_input, Qt.ItemDataRole.EditRole)
    entry = f.owner.queued[0]
    command = entry["command"]
    assert command.expected_revision == "1", "Fresh UUID must not silently rebase a hidden cloud change"
    assert command.idempotency_key != f.original["command"].idempotency_key
    assert command.revision_scope == "field" and entry["context"]["old_value"] == "10"
    reopened = PendingHistoryStore(f.root, protector=_Protector())
    assert reopened.drafts(("org", "account"))[0] == f.old_disk
    assert reopened.drafts(("org", "account"))[1]["commands"][0]["expected_revision"] == "1"
    sent, completed, errors = [], [], []

    def endpoint(request):
        body = json.loads(request.content)
        sent.append(body)
        assert body["expected_revision"] == "1"
        if field_revision == "2":
            return httpx.Response(409, json={"code": "revision_conflict", "message": "synthetic field changed",
                "current_value": "remote-base", "current_revision": "2"})
        payload = {"value": body["payload"]["new_value"]}
        return httpx.Response(200, json={"revision": "3", "event_sequence": 3,
            "authoritative": payload, "content_hash": canonical_content_hash(payload)})

    with httpx.Client(transport=httpx.MockTransport(endpoint)) as client:
        adapter = HttpxCloudRuntimeAdapter(base_url="https://synthetic.invalid", token_provider=lambda: "test",
            session_id_provider=lambda: "synthetic", session_registrar=lambda: SessionReady(user_id="account", session_id="synthetic", active=True), client=client)
        runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(f.root / "synthetic-cache.sqlite"))
        worker = CloudMutationWorker(runtime=runtime, command=command, generation=1,
            pending_store=f.store, pending_identity=("org", "account"))
        worker.completed.connect(lambda generation, result: completed.append(result))
        worker.failed.connect(lambda generation, error: errors.append(error))
        worker.run()
        assert len(sent) == 1
        if field_revision == "2":
            assert not completed and len(errors) == 1 and isinstance(errors[0], CloudRuntimeConflictError)
            dialog = CloudRevisionConflictDialog(errors[0], new_input)
            assert dialog.cloud_value_label.text() == "remote-base"
            assert dialog.proposed_value_label.text() == new_input
            assert str(dialog.decision) == "cancel"
            sip.delete(dialog)
        else:
            assert not errors and len(completed) == 1
        sip.delete(worker)


@pytest.mark.parametrize("change", ["operation", "dependency", "revision_scope"])
def test_changed_mutation_contract_retains_latest_input_without_dispatch(failed_input, change):
    f = failed_input
    if change == "operation":
        f.descriptor["operation"] = "delete"
    elif change == "dependency":
        f.descriptor["payload"]["project_id"] = "other-project"
    else:
        f.descriptor["revision_scope"] = "row"
    assert f.model.setData(f.index, "26", Qt.ItemDataRole.EditRole)
    assert not f.owner.queued
    assert f.owner._v2_current_unsaved_edits()[0]["command"] == f.original["command"]
    assert f.owner._v2_current_unsaved_edits()[0]["context"]["proposed_value"] == "26"
    assert f.row.cells[f.field] == "26"
    assert t("status.cloud.unsaved_contract_conflict") in f.owner.lbl_table_hint.text()
    assert f.store.drafts(("org", "account")) == [f.old_disk]
