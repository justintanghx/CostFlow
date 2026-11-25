"""Real scoped Qt entries retain local failures in their originating grid."""
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel

from costflow.app.controllers.authority_access import AuthorityAccessMixin
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.db import Database
from costflow.services.cloud_runtime import CloudScope, MutationCommand
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.i18n import t
from costflow.services.queued_edits import draft_record
from costflow.services.scoped_views import Scope
from costflow.views.grid import Grid, GridChoice, GridRow
from costflow.views.grid_columns import ViewMode
from costflow.views.parent_full_row_dialog import ParentFullRowDialog
from costflow.views.scoped_workbench_dialog import VIEW_BUTTONS, ScopedWorkbenchDialog
from tests.test_atomic_mutation_worker import _commands
from tests.test_cloud_runtime import _Protector


@pytest.mark.parametrize("kind", ["workbench", "parent"])
@pytest.mark.parametrize("field,old,proposed,newer", [
    ("remark", "old", "proposal", "newer"),
    ("attributed_contract", "old-contract", GridChoice("Agreement A", "a"), GridChoice("Agreement B", "b")),
])
def test_scoped_sqlite_failure_retry_and_isolated_repaint(qapp, tmp_path, monkeypatch, kind, field, old, proposed, newer):
    _exercise_scoped_sqlite_failure(qapp, tmp_path, monkeypatch, kind, field, old, proposed, newer)


@pytest.mark.parametrize("retained_filter", ["text", "header"])
def test_workbench_prefilter_local_input_after_other_mode_bundle_refresh(qapp, tmp_path, monkeypatch, retained_filter):
    _exercise_scoped_sqlite_failure(qapp, tmp_path, monkeypatch, "workbench",
                                   "remark", "old", "proposal", "newer", retained_filter=retained_filter)


def _exercise_scoped_sqlite_failure(qapp, tmp_path, monkeypatch, kind, field, old, proposed, newer, *, retained_filter=None):
    from costflow.app.controllers import cloud_authority

    class Surface(CloudAuthorityMixin, AuthorityAccessMixin):
        _v2_view_mode = ViewMode.FLOW

        def _current_user_id(self):
            return "account"

        def _v2_scoped_cloud_session_id(self):
            return "synthetic-session"

        def _v2_start_next_authoritative_mutation(self):
            self.started.extend(self._v2_cloud_mutation_queue)
            self._v2_cloud_mutation_queue = []

    owner = Surface()
    owner.started = []
    owner._v2_cloud_runtime = object()
    owner._v2_cloud_mutation_factory = MutationCommand
    owner._v2_cloud_org_id, owner._v2_cloud_account_id = "org", "account"
    snapshot = SimpleNamespace(scope=CloudScope("account", "org", "project", "flow"), revision="1")
    owner._v2_cloud_snapshot = snapshot
    owner.lbl_table_hint = QLabel()
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    original = draft_record({"command": _commands()[0], "context": {}}, "uncertain")
    store.save_draft(("org", "account"), original)
    owner._v2_undo_stack = SimpleNamespace(store=store, blocks_new_edits=lambda: False, pending=None)
    main = Grid()
    main.set_view_mode(ViewMode.FLOW)
    main_row = GridRow(row_id="same-local-id", record_id=1, level=0,
                       cells={field: "main-not-the-target"}, raw_cells={field: "main-not-the-target"})
    main.set_rows([main_row])
    owner._v2_dyn_grid = main
    descriptor = dict(operation="upsert", entity_type="split_row", entity_id="scoped-target",
                      field_key=field, revision_scope="row", expected_revision=0,
                      payload={"project_id": "project", "field_key": field})
    meta = {"same-local-id": dict(entity_type="split_row", entity_id="scoped-target", row_revision="0", field_revisions={field: "0"}, field_mutations={field: descriptor})}
    owner._v2_cloud_row_metadata = {"same-local-id": {**meta["same-local-id"],
        "field_mutations": {field: {**descriptor, "entity_id": "main-other-target"}}}}
    row = GridRow(row_id="same-local-id", record_id=2, level=0, cells={field: old},
                  raw_cells={field: old, "__cloud_dropdown_sources": {field: {"options": [{"value": "a", "revision": 1}, {"value": "b", "revision": 1}]}}},
                  source_key="synthetic", record_key="record", source_row_id="scoped-target",
                  semantic_edit_values={field: old}, editable_override={field})
    def callback(*args):
        return owner._v2_submit_scoped_authoritative_cell_edit(dialog, *args)
    preferences_db = Database(str(tmp_path / "preferences.sqlite"))
    if kind == "parent":
        dialog = ParentFullRowDialog(on_cell_edited=callback)
        dialog.set_authoritative_record(source={"source_type": "synthetic", "record_key": "record"},
                                        snapshot=snapshot, rows=[row], row_metadata=meta)
    else:
        dialog = ScopedWorkbenchDialog(preferences_db, Scope("project_id", "project"), cloud_authority=True,
                                       on_cell_edited=callback)
        dialog._on_authority_repaint = lambda: owner._v2_overlay_queued_edit_values(dialog=dialog)
        dialog._on_authority_project_rows = lambda rows: owner._v2_project_scoped_edit_rows(dialog, rows)
        rows = {mode: [row] if mode == ViewMode.FLOW else [] for mode, _ in VIEW_BUTTONS}
        contexts = {mode: {"snapshot": SimpleNamespace(scope=replace(snapshot.scope, view_key=mode.value), revision="1"),
                           "row_metadata": meta} for mode, _ in VIEW_BUTTONS}
        dialog.set_authoritative_bundle(rows_by_mode=rows, columns_by_mode={ViewMode.FLOW: main.grid_model().columns()},
                                        context_by_mode=contexts, project_ids=["project"], revision="1")
        dialog.set_view_mode(ViewMode.FLOW)
        assert dialog.grid.grid_model().rows()[0] is row, "No proposal keeps the original path"
    monkeypatch.setattr(cloud_authority, "log_exception", lambda *args, **kwargs: None)
    model = dialog.grid.grid_model()
    index = model.index(0, next(i for i, c in enumerate(model.columns()) if c.key == field))
    before = store.path.read_bytes()
    permission_state = (set(model._pending_editable_cells), model._pending_leaf_edit_busy,
                        set(getattr(model, "_pending_blocked_cells", ())), model._business_read_only)
    try:
        with sqlite3.connect(store.path) as blocker:
            blocker.execute("begin exclusive")
            assert model.setData(index, proposed, Qt.ItemDataRole.EditRole)
        assert not owner.started and store.path.read_bytes() == before
        retained = owner._v2_current_unsaved_edits()[0]
        label = proposed.label if isinstance(proposed, GridChoice) else proposed
        assert retained["context"]["unsaved_display_value"] == label
        assert row.cells[field] == label and row.semantic_edit_values[field] == old
        assert t("status.cloud.draft_store_failed") in dialog.status_label.text()
        assert main_row.cells[field] == "main-not-the-target"
        assert (model._pending_editable_cells, model._pending_leaf_edit_busy,
                set(getattr(model, "_pending_blocked_cells", ())), model._business_read_only) == permission_state
        if kind == "workbench":
            from costflow.services.header_filter_spec import HeaderFilterSpec

            # Ordinary text/header filtering must not hide the save error,
            # even when it filters out the edited row itself.
            dialog.search_edit.setText("no-synthetic-match")
            assert model.rowCount() == 0
            assert t("status.cloud.draft_store_failed") in dialog.status_label.text()
            assert "font-weight:bold" in dialog.status_label.styleSheet()
            dialog.search_edit.clear()
            dialog._header_filters()[field] = HeaderFilterSpec(selected_values={"no-synthetic-match"})
            dialog.apply_local_filter()
            assert model.rowCount() == 0
            assert t("status.cloud.draft_store_failed") in dialog.status_label.text()
            dialog._header_filters().clear()
            dialog.apply_local_filter()
            # The retained query/filter matches only X, never the refreshed A.
            if retained_filter == "text":
                dialog.search_edit.setText(label)
            elif retained_filter == "header":
                dialog._header_filters()[field] = HeaderFilterSpec(selected_values={label})
                dialog._persist_header_state_for_mode(ViewMode.FLOW)
                dialog.apply_local_filter()
            assert model.rowCount() == 1
            # While another mode is active, a whole bundle replaces FLOW rows.
            # Returning to FLOW must project X before the one filter pass.
            dialog.set_view_mode(ViewMode.COST_CODE)
            row = replace(row, cells={field: old}, semantic_edit_values={field: old})
            rows[ViewMode.FLOW] = [row]
            dialog.set_authoritative_bundle(rows_by_mode=rows,
                columns_by_mode={ViewMode.FLOW: main.grid_model().columns()},
                context_by_mode=contexts, project_ids=["project"], revision="2")
            assert t("status.cloud.draft_store_failed") not in dialog.status_label.text()
            dialog.set_view_mode(ViewMode.FLOW)
            assert model.rowCount() == 1, "Filtering refreshed A must not discard a row whose local value X matches"
            assert row.cells[field] == old and row.semantic_edit_values[field] == old
            assert model.rows()[0] is not row
            row = model.rows()[0]
            assert row.cells[field] == label and row.raw_cells[field] == old
            assert retained["command"].expected_revision == "0"
            assert owner._v2_current_unsaved_edits() == (retained,)
            assert not owner.started and store.path.read_bytes() == before
            assert t("status.cloud.draft_store_failed") in dialog.status_label.text()
            assert "font-weight:bold" in dialog.status_label.styleSheet()
            # A foreign account or project scope cannot acquire this overlay.
            for account, project in (("other-account", "project"), ("account", "other-project")):
                owner._v2_cloud_account_id = account
                foreign = replace(row, cells={field: "foreign-base"}, semantic_edit_values={field: "foreign-base"})
                foreign_contexts = {mode: {"snapshot": SimpleNamespace(scope=CloudScope(account, "org", project, mode.value)),
                                           "row_metadata": meta} for mode, _ in VIEW_BUTTONS}
                dialog.set_authoritative_bundle(rows_by_mode={**rows, ViewMode.FLOW: [foreign]},
                    columns_by_mode={ViewMode.FLOW: main.grid_model().columns()},
                    context_by_mode=foreign_contexts, project_ids=[project], revision="3")
                assert foreign.cells[field] == "foreign-base"
                assert t("status.cloud.draft_store_failed") not in dialog.status_label.text()
            owner._v2_cloud_account_id = "account"
            dialog.set_authoritative_bundle(rows_by_mode=rows,
                columns_by_mode={ViewMode.FLOW: main.grid_model().columns()},
                context_by_mode=contexts, project_ids=["project"], revision="4")
            assert model.rowCount() == 1
            row = model.rows()[0]
            assert row.cells[field] == label and owner._v2_current_unsaved_edits() == (retained,)
            dialog.search_edit.clear()
            dialog._header_filters().clear()
            dialog._persist_header_state_for_mode(ViewMode.FLOW)
            dialog.apply_local_filter()
            row = model.rows()[0]
            # Pre-filter projection only accesses proposal positions. It cannot
            # iterate the base table or mutate its server display/raw/CAS data.
            base_rows = list(dialog._base_rows)
            class IndexedProjectionRows:
                def __len__(self):
                    return len(base_rows)

                def __getitem__(self, position):
                    return base_rows[position]

                def __setitem__(self, position, value):
                    base_rows[position] = value

                def __iter__(self):
                    raise AssertionError("proposal projection scanned the whole table")

            owner._v2_project_scoped_edit_rows(dialog, IndexedProjectionRows())
            assert base_rows[0] is not dialog._base_rows[0]
            assert dialog._base_rows[0].cells[field] == old
            assert base_rows[0].cells[field] == label
            # Repaint looks up only proposal rows, never iterates the full grid.
            actual_rows = model.rows()
            class IndexedOnlyRows:
                def __getitem__(self, position):
                    return actual_rows[position]

                def __iter__(self):
                    raise AssertionError("local proposal repaint scanned the whole grid")

            with monkeypatch.context() as bounded:
                bounded.setattr(model, "rows", lambda: IndexedOnlyRows())
                owner._v2_overlay_queued_edit_values(dialog=dialog)
            index = model.index(0, next(i for i, c in enumerate(model.columns()) if c.key == field))
        # The same contract selection cannot silently adopt a new allocation
        # dependency version while its unsaved proposal is being retried.
        if field == "attributed_contract":
            row.raw_cells["__cloud_dropdown_sources"][field]["options"][0]["revision"] = 2
        # The same value really submits again after the SQLite lock is gone.
        assert model.setData(index, proposed, Qt.ItemDataRole.EditRole)
        assert len(owner.started) == 1 and not owner._v2_current_unsaved_edits()
        if field == "attributed_contract":
            assert owner.started[0]["command"].payload["expected_allocation_revision"] == 1
        real_save = store.save_draft
        monkeypatch.setattr(store, "save_draft", lambda *args, **kwargs: original)
        assert model.setData(index, newer, Qt.ItemDataRole.EditRole)
        newer_entry = owner._v2_current_unsaved_edits()[0]
        assert owner._v2_save_edit_draft(owner.started[0], "saved", remove=True)
        # Install an actual refreshed dialog bundle, as an older receipt/read
        # completion would. The publication hook must reapply the newer proposal.
        row = replace(row, cells={field: old}, semantic_edit_values={field: old})
        if kind == "parent":
            dialog.set_authoritative_record(source={"source_type": "synthetic", "record_key": "record"},
                                            snapshot=snapshot, rows=[row], row_metadata=meta)
        else:
            rows[ViewMode.FLOW] = [row]
            # The read-projection input is synthetic; publication identity checks,
            # real dialog publication and its overlay hook are not stubbed.
            snapshots = [SimpleNamespace(scope=replace(snapshot.scope, view_key=mode.value),
                                         revision="2", content_hash="synthetic") for mode, _ in VIEW_BUTTONS]
            owner._v2_cloud_grid_rows_with_metadata = lambda snap, mode, **kwargs: (rows[mode], False, meta)
            request = (id(dialog), "account", "org", ("project",), "project_id", ("project",),
                       id(owner._v2_cloud_runtime), 0, "synthetic-session")
            owner._v2_scoped_bundle_requests = {id(dialog): (2, request, dialog)}
            owner._v2_on_scoped_workbench_bundle_loaded(2, request,
                {"snapshots": snapshots, "session_identity": ("account", "synthetic-session")})
        if kind == "parent":
            owner._v2_overlay_queued_edit_values(dialog=dialog)
        qapp.processEvents()
        index = model.index(0, next(i for i, c in enumerate(model.columns()) if c.key == field))
        if kind == "workbench":
            assert row.cells[field] == old, "Local projection must not mutate fresh cloud-base display"
            row = model.rows()[0]
        assert row.cells[field] == (newer.label if isinstance(newer, GridChoice) else newer)
        assert t("status.cloud.draft_store_failed") in dialog.status_label.text()
        assert owner._v2_current_unsaved_edits() == (newer_entry,)
        owner._v2_cloud_account_id = "other-account"
        row.cells[field] = "other-account-visible"
        owner._v2_overlay_queued_edit_values()
        assert row.cells[field] == "other-account-visible"
        owner._v2_cloud_account_id = "account"
        owner._v2_overlay_queued_edit_values()
        # Correcting back to the previous semantic value is not a silent no-op.
        monkeypatch.setattr(store, "save_draft", real_save)
        assert model.setData(index, proposed, Qt.ItemDataRole.EditRole)
        assert len(owner.started) == 2 and not owner._v2_current_unsaved_edits()
        monkeypatch.setattr(store, "save_draft", lambda *args, **kwargs: original)
        assert model.setData(index, newer, Qt.ItemDataRole.EditRole)
        retained = owner._v2_current_unsaved_edits()[0]
        dialog.close()
        owner._v2_overlay_queued_edit_values()
        sip.delete(dialog)  # The Python wrapper can outlive its C++ widget.
        owner._v2_overlay_queued_edit_values()
        assert owner._v2_current_unsaved_edits() == (retained,)
        assert main_row.cells[field] == "main-not-the-target"
        assert PendingHistoryStore(tmp_path, protector=_Protector()).drafts(("org", "account"))[0] == original
    finally:
        if not sip.isdeleted(dialog):
            dialog.close()
            sip.delete(dialog)
        main.close()
        sip.delete(main)
        sip.delete(owner.lbl_table_hint)
        qapp.processEvents()
        preferences_db.close()


def test_exact_record_real_publication_preserves_unsaved_input_without_model_reset(qapp, tmp_path, monkeypatch):
    """Exercise source payload validation, row projection, publication and retry."""
    from costflow.app.controllers import cloud_authority
    from costflow.app.controllers.source_data import SourceRowIdentity
    from tests.test_parent_full_row_dialog import _flow_record_payload, _ParentControllerWindow

    class Window(_ParentControllerWindow):
        def _v2_submit_scoped_authoritative_cell_edit(self, *args):
            return CloudAuthorityMixin._v2_submit_scoped_authoritative_cell_edit(self, *args)

        def _v2_start_next_authoritative_mutation(self):
            self.started.extend(self._v2_cloud_mutation_queue)
            self._v2_cloud_mutation_queue = []

    payload = _flow_record_payload()
    owner = Window(payload, admin=True)
    owner.started = []
    owner._v2_cloud_runtime = object()
    owner.lbl_table_hint = QLabel(owner)
    store = PendingHistoryStore(tmp_path, protector=_Protector())
    original = draft_record({"command": _commands()[0], "context": {}}, "uncertain")
    store.save_draft(("local", "account-1"), original)
    owner._v2_undo_stack = SimpleNamespace(store=store, blocks_new_edits=lambda: False, pending=None)
    dialog = ParentFullRowDialog(parent=owner,
        on_cell_edited=lambda *args: owner._v2_submit_scoped_authoritative_cell_edit(dialog, *args))
    identity = SourceRowIdentity(source_key="speed_lark", record_key="record-1")

    def publish(generation):
        dialog._source_data_generation = generation
        request = owner._v2_parent_full_row_request_identity(dialog, identity)
        dialog._source_data_request_identity = request
        owner._v2_accept_parent_full_row_payload(dialog, identity, payload,
                                               generation=generation, request_identity=request)

    monkeypatch.setattr(cloud_authority, "log_exception", lambda *args, **kwargs: None)
    try:
        publish(1)
        model = dialog.grid.grid_model()
        index = model.index(0, next(i for i, c in enumerate(model.columns()) if c.key == "split_amount"))
        before = store.path.read_bytes()
        with sqlite3.connect(store.path) as blocker:
            blocker.execute("begin exclusive")
            assert model.setData(index, "45.00", Qt.ItemDataRole.EditRole)
        assert store.path.read_bytes() == before and not owner.started
        resets, changes = [], []
        model.modelReset.connect(lambda: resets.append(True))
        model.dataChanged.connect(lambda *args: changes.append(True))
        publish(2)
        assert not resets and changes, "This exact-record refresh uses replace_flat_rows, not modelReset"
        row = model.rows()[0]
        assert row.cells["split_amount"] == "45.00"
        assert row.semantic_edit_values["split_amount"] == "40.00"
        assert t("status.cloud.draft_store_failed") in dialog.status_label.text()
        assert model.setData(index, "45.00", Qt.ItemDataRole.EditRole)
        assert len(owner.started) == 1 and not owner._v2_current_unsaved_edits()
        assert store.drafts(("local", "account-1"))[0] == original
    finally:
        dialog.close()
        sip.delete(owner)
        qapp.processEvents()


def test_open_workbench_keeps_all_tabs_searchable_during_refresh(qapp, tmp_path):
    from costflow.views.grid_columns import visible_columns

    db = Database(str(tmp_path / "workbench.sqlite"))
    edits = []
    dialog = ScopedWorkbenchDialog(db, Scope("project_id", "project"), cloud_authority=True,
                                   on_cell_edited=lambda *args: edits.append(args))
    try:
        rows, columns, contexts = {}, {}, {}
        for mode, _ in VIEW_BUTTONS:
            columns[mode] = visible_columns(mode, set())
            field = columns[mode][0].key
            rows[mode] = [GridRow(row_id=mode.value, record_id=1, level=2,
                                  cells={field: "retained value"}, editable_override={field})]
            contexts[mode] = {"snapshot": mode.value}
        dialog.set_authoritative_bundle(rows_by_mode=rows, columns_by_mode=columns, context_by_mode=contexts,
                                        project_ids=["project"], revision="old")
        assert dialog.retain_readable_bundle()
        for mode, _ in VIEW_BUTTONS:
            dialog.set_view_mode(mode)
            dialog.search_edit.setText("retained")
            model = dialog.grid.grid_model()
            assert [row.row_id for row in model.rows()] == [mode.value]
            assert dialog.search_edit.isEnabled() and dialog.authority_context() == {}
            assert not model.flags(model.index(0, 0)) & Qt.ItemFlag.ItemIsEditable
            dialog._cell_edited(mode.value, columns[mode][0].key, "retained value", "new")
            assert edits == []
            dialog.search_edit.setText("no match")
            assert model.rowCount() == 0
        dialog.set_authoritative_bundle(rows_by_mode=rows, columns_by_mode=columns, context_by_mode=contexts,
                                        project_ids=["project"], revision="new")
        assert dialog.authority_context() == contexts[dialog.current_mode]
        dialog.set_authority_unavailable({"message_key": "dlg.scoped.authority.session_scope_changed"})
        assert dialog.grid.grid_model().rowCount() == 0
        assert not dialog.retain_readable_bundle()
    finally:
        dialog.close()


def test_workbench_worker_emits_complete_local_bundle_before_network_failure(qapp):
    from costflow.workers.cloud_runtime_worker import CloudScopeBundleWorker

    scopes = tuple(CloudScope("acct", "org", "project", mode.value) for mode, _ in VIEW_BUTTONS)
    cached = {scope.view_key: SimpleNamespace(scope=scope) for scope in scopes}
    def load_local(scope, *, last_known):
        assert last_known
        return cached[scope.view_key]
    def load_online(scope):
        raise TimeoutError("offline")
    runtime = SimpleNamespace(load_validated_view_snapshot=load_local, load_authoritative_snapshot=load_online,
                              ensure_session_ready=lambda: SimpleNamespace(active=True, user_id="acct", session_id="sess"))
    worker = CloudScopeBundleWorker(runtime=runtime, scopes=scopes, generation=3,
                                    request_identity=("same",), preview_workbench=True)
    seen = []
    worker.last_known.connect(lambda _, __, data: seen.append(data))
    worker.loaded.connect(lambda *args: pytest.fail("no fresh online data"))
    worker.failed.connect(lambda _, __, error: seen.append(type(error)))
    worker.run()
    assert seen == [{"session_identity": ("acct", "sess"), "snapshots": tuple(cached.values()), "read_only": True}, TimeoutError]
