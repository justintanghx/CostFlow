"""Amount receipts must survive navigation without gaining stale view authority.

Real Qt, HttpCloudRuntime and isolated SQLite; the server adapter is synthetic.
"""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QLineEdit

from costflow.views.grid_columns import ViewMode


@pytest.mark.parametrize("phase", ["loading", "loaded"])
@pytest.mark.parametrize("fault", [None, "hash", "identity", "revision", "event", "origin_scope"])
def test_retired_amount_receipt_keeps_its_original_contract(phase, fault):
    import copy
    from types import SimpleNamespace

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin, _cloud_scope_identity
    from costflow.services.cloud_runtime import CloudScope, MutationCommand, canonical_content_hash

    original_scope = CloudScope("account", "org", "project", "cost_code")
    destination = CloudScope("account", "org", "project", "supplier")
    original = SimpleNamespace(scope=original_scope, event_sequence=7)
    descriptor = {"entity_type": "split_row", "entity_id": "leaf", "revision_scope": "row"}
    metadata = {
        "field_revisions": {"split_amount": "1"},
        "field_mutations": {"split_amount": descriptor},
    }

    class Surface(CloudAuthorityMixin):
        _v2_view_mode = ViewMode.SUPPLIER

        def _v2_cloud_scope_for_mode(self, mode):
            return destination

    surface = Surface()
    surface._v2_cloud_snapshot = (
        original if phase == "loading" else SimpleNamespace(scope=destination, event_sequence=19)
    )
    surface._v2_cloud_row_metadata = {"unrelated": {"must_remain": "unchanged"}}
    before = copy.deepcopy(surface._v2_cloud_row_metadata)
    command = MutationCommand(
        operation="update",
        entity_type="split_row",
        entity_id="leaf",
        field_key="split_amount",
        expected_revision="1",
        payload={},
        idempotency_key="once",
        client_mutation_id="once",
    )
    context = {
        "row_id": "leaf",
        "scope_identity": _cloud_scope_identity(original_scope),
        "authority_snapshot": original,
        "authority_meta": metadata,
    }
    body = {"row_id": "leaf", "split_amount": "264.00", "revision": "2"}
    if fault == "identity":
        body["row_id"] = "other-leaf"
    if fault == "revision":
        body["revision"] = "3"
    if fault == "origin_scope":
        context["authority_snapshot"] = SimpleNamespace(scope=destination, event_sequence=7)
    result = SimpleNamespace(
        revision="2",
        event_sequence=7 if fault == "event" else 8,
        content_hash="wrong" if fault == "hash" else canonical_content_hash(body),
        payload=body,
    )
    outcome = surface._v2_apply_completed_amount_mutation(
        {"command": command, "context": context}, result
    )
    assert outcome == ("retired" if fault is None else False)
    assert surface._v2_cloud_row_metadata == before


@pytest.mark.parametrize("timing", ["after_ack", "before_ack"])
def test_real_runtime_ack_then_pending_navigation_then_new_publication(
    loaded_window, qapp, tmp_path, timing
):
    import copy
    import threading
    from dataclasses import replace

    import test_cloud_view_authority as support

    from costflow.services.cloud_runtime import (
        CloudRuntimeError,
        CloudScope,
        HttpCloudRuntime,
        MutationCommand,
        MutationResult,
        SessionReady,
        SnapshotEnvelope,
        SnapshotManifest,
        VerifiedSnapshotStore,
        canonical_content_hash,
    )
    from costflow.services.i18n import t

    scope = CloudScope("u1", "org1", "p1", "cost_code")
    other = replace(scope, view_key="supplier")

    def formal(envelope):
        m = envelope.manifest
        payload = copy.deepcopy(envelope.payload)
        # The retained UI-layer helper omits transport completion counts.
        # Populate the real runtime protocol instead of relaxing its validator.
        payload["presentation"]["authority_evidence"]["project_row_counts"] = {
            m.scope.project_id: len(payload["rows"])
        }
        return SnapshotEnvelope(
            SnapshotManifest(
                scope=m.scope,
                revision=m.revision,
                content_hash=support._hash(payload),
                event_sequence=m.event_sequence,
                total_count=m.total_count,
                state=m.state,
                presentation_contract_version=m.presentation_contract_version,
            ),
            payload,
        )

    old = formal(support._editable_cost_code_split_envelope(scope))
    supplier = formal(support._envelope(other))

    class Protector:
        def protect(self, value):
            return b"test-only:" + value

        def unprotect(self, value):
            assert value.startswith(b"test-only:")
            return value[len(b"test-only:") :]

    class Adapter:
        pending = False
        sent = []
        current = old
        mutation_started = threading.Event()
        release_mutation = threading.Event()

        def ensure_session_ready(self):
            return SessionReady("u1", "synthetic-session", True)

        def get_edit_history(self, *, expected_user_id=""):
            assert expected_user_id == "u1"
            return {"revision": 0, "undo": [], "redo": []}

        def fetch_snapshot_manifest(self, requested):
            if requested.view_key == "cost_code" and self.pending:
                error = CloudRuntimeError("project changes are awaiting publication")
                error.status_code = 503
                error.code = "runtime_snapshot_pending"
                error.diagnostics_id = "2" * 32
                raise error
            if requested.view_key == "supplier":
                return supplier.manifest
            if requested.view_key == "cost_code":
                return self.current.manifest
            raise RuntimeError("No synthetic envelope for this optional view")

        def fetch_snapshot(self, manifest):
            return copy.deepcopy(
                supplier if manifest.scope.view_key == "supplier" else self.current
            )

        def submit_mutation(self, command, *, expected_user_id=""):
            assert expected_user_id == "u1"
            self.sent.append(command)
            self.mutation_started.set()
            if timing == "before_ack" and not self.release_mutation.wait(4):
                raise RuntimeError("Controlled test ACK was not released")
            self.pending = True
            body = {"row_id": "split-row-1", "split_amount": "264.00", "revision": "field-r2"}
            return MutationResult("field-r2", canonical_content_hash(body), 8, body)

        def stream_scope_changes(
            self, requested, *, last_event_id, stop_event=None, admission_event=None
        ):
            if admission_event is not None:
                admission_event.set()
            if stop_event is not None:
                stop_event.wait(1)
            yield from ()

    adapter = Adapter()
    runtime = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "synthetic-cache.sqlite", protector=Protector()),
        authorized_project_ids=("p1",),
    )
    window = loaded_window
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="u1",
        org_id="org1",
        project_id="p1",
        authorized_project_ids=("p1",),
        scope_factory=CloudScope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.COST_CODE
    assert window._v2_request_authoritative_view()
    assert support._wait_until(qapp, lambda: window._v2_cloud_snapshot is not None), (
        window._v2_cloud_publication_error,
        window.lbl_table_hint.text(),
    )
    original = window._v2_cloud_snapshot
    model = window._v2_dyn_grid.grid_model()
    r = next(i for i, row in enumerate(model.rows()) if row.row_id == "projection-detail-1")
    c = next(i for i, col in enumerate(model.columns()) if col.key == "split_amount")
    if timing == "before_ack":
        grid = window._v2_dyn_grid
        grid.show()
        grid.setCurrentIndex(model.index(r, c))
        grid.setFocus()
        grid.edit(model.index(r, c))
        qapp.processEvents()
        editor = grid.indexWidget(model.index(r, c))
        assert isinstance(editor, QLineEdit)
        editor.selectAll()
        QTest.keyClicks(editor, "264")
        assert not adapter.sent
        window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
        try:
            assert support._wait_until(qapp, lambda: adapter.mutation_started.is_set())
            assert support._wait_until(
                qapp,
                lambda: (
                    window._v2_cloud_snapshot is not None
                    and window._v2_cloud_snapshot.scope.view_key == "supplier"
                ),
            )
        finally:
            adapter.release_mutation.set()
        assert support._wait_for_cloud_mutations_to_drain(window, qapp)
        assert not window._v2_cloud_last_mutation_error, window._v2_cloud_last_mutation_error
        assert not window._v2_cloud_publication_error, window._v2_cloud_publication_error
    else:
        assert model.setData(model.index(r, c), "264", Qt.ItemDataRole.EditRole)
        assert support._wait_for_cloud_mutations_to_drain(window, qapp)
        assert (
            next(row for row in model.rows() if row.row_id == "projection-detail-1").cells[
                "split_amount"
            ]
            == "264.00"
        )
        assert not window._v2_restore_cached_authoritative_view(ViewMode.COST_CODE)
        window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
        assert support._wait_until(
            qapp,
            lambda: (
                window._v2_cloud_snapshot is not None
                and window._v2_cloud_snapshot.scope.view_key == "supplier"
            ),
        )
    assert len(adapter.sent) == 1
    assert not runtime.is_view_snapshot_current(original)
    window._v2_on_view_mode_changed(ViewMode.COST_CODE)
    assert support._wait_until(qapp, lambda: window.__dict__.get("_v2_cloud_loading_scope") is None)
    timer = window.__dict__.get("_v2_cloud_read_recovery_timer")
    if timer is not None:
        timer.stop()
    model = window._v2_dyn_grid.grid_model()
    assert model._business_read_only
    assert window._v2_cloud_showing_last_known
    assert t("status.cloud.results_pending") in window.lbl_table_hint.text()
    assert (
        next(row for row in model.rows() if row.row_id == "projection-detail-1").cells[
            "split_amount"
        ]
        == "0.00"
    )
    new_payload = copy.deepcopy(old.payload)
    detail = next(row for row in new_payload["rows"] if row["row_key"] == "projection-detail-1")
    detail["values"]["split_amount"] = "264.00"
    detail["field_revisions"]["split_amount"] = "field-r2"
    detail["field_mutations"]["split_amount"]["expected_revision"] = "field-r2"
    header = next(row for row in new_payload["rows"] if row["row_key"] == "cost-l3")
    header["values"]["split_amount"] = "264.00"
    new_manifest = replace(
        old.manifest,
        revision="cost-code:r2",
        content_hash=support._hash(new_payload),
        event_sequence=9,
    )
    adapter.current = SnapshotEnvelope(new_manifest, new_payload)
    adapter.pending = False
    assert window._v2_request_authoritative_view()
    assert support._wait_until(qapp, lambda: window.__dict__.get("_v2_cloud_loading_scope") is None)
    assert not window._v2_cloud_showing_last_known
    assert not model._business_read_only
    assert (
        next(row for row in model.rows() if row.row_id == "projection-detail-1").cells[
            "split_amount"
        ]
        == "264.00"
    )
    assert (
        next(row for row in model.rows() if row.row_id == "cost-l3").cells["split_amount"]
        == "264.00"
    )
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert support._wait_until(
        qapp,
        lambda: (
            window._v2_cloud_snapshot is not None
            and window._v2_cloud_snapshot.scope.view_key == "supplier"
        ),
    )
    window._v2_on_view_mode_changed(ViewMode.COST_CODE)
    assert support._wait_until(
        qapp,
        lambda: (
            window._v2_cloud_snapshot is not None
            and window._v2_cloud_snapshot.scope.view_key == "cost_code"
        ),
    )
    rows = {row.row_id: row for row in model.rows()}
    assert rows["projection-detail-1"].cells["split_amount"] == "264.00"
    assert rows["cost-l3"].cells["split_amount"] == "264.00"
    assert len(adapter.sent) == 1
    runtime.close()
    reopened = HttpCloudRuntime(
        adapter,
        cache=VerifiedSnapshotStore(tmp_path / "synthetic-cache.sqlite", protector=Protector()),
        authorized_project_ids=("p1",),
    )
    cold = reopened.load_authoritative_snapshot(scope)
    assert cold.manifest.revision == "cost-code:r2"
    persisted = {row["row_key"]: row for row in cold.payload["rows"]}
    assert persisted["projection-detail-1"]["values"]["split_amount"] == "264.00"
    assert persisted["cost-l3"]["values"]["split_amount"] == "264.00"
    assert len(adapter.sent) == 1
    reopened.close()


def test_explicit_permission_rejection_never_replaces_verified_amount(
    loaded_window, qapp, monkeypatch
):
    import test_cloud_view_authority as support

    from costflow.services.cloud_runtime import CloudRuntimeError

    scope = support._Scope("acct", "org", "project", "flow")

    class Rejected(support._Runtime):
        def submit_mutation(self, command):
            self.mutations.append(command)
            error = CloudRuntimeError("synthetic permission rejection")
            error.status_code = 403
            error.code = "mutation_permission_denied"
            error.diagnostics_id = "1" * 32
            raise error

    runtime = Rejected({"flow": support._editable_flow_envelope(scope)})
    probe = support._prepare_split_amount_edit(loaded_window, qapp, monkeypatch, runtime, scope)
    model = support._optimistic_split_amount_edit(loaded_window, "264")
    assert support._wait_for_cloud_mutations_to_drain(loaded_window, qapp)
    assert len(runtime.mutations) == 1
    assert model.rows()[0].cells["split_amount"] == "0.00"
    assert loaded_window._v2_cloud_snapshot is probe.initial_snapshot
    assert loaded_window._v2_cloud_last_mutation_error
    assert loaded_window._v2_cloud_publication_error
    assert loaded_window.lbl_table_hint.text()
