"""A recognized-code move must replace one displayed source leaf."""

import copy
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt

from costflow.services.cloud_runtime import MutationCommand, canonical_content_hash
from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import (
    _editable_recognized_project_envelope,
    _Envelope,
    _Manifest,
    _Runtime,
    _Scope,
    _wait_until,
)


def _cost_code_envelope(scope, source_key, *, changed):
    from business_api.runtime_snapshots import normalize_runtime_snapshot
    from costflow.services.cloud_runtime import canonical_snapshot_content_hash
    from costflow.services.project_fact_snapshot import materialize_project_view
    from costflow.services.project_fact_views import build_project_view_native
    from costflow.services.project_facts import pack_project_facts, project_facts_content_hash
    from tests.test_project_fact_views import _fixture

    data, original = _fixture()
    leaf = data["flows"][0]
    leaf.update(source_key=source_key, split_amount=575, flow_amount=575, level=0,
                recognized_project_id="project-1", recognized_project_name="Project One",
                recognized_cost_code_state="user" if changed else "confirmed",
                row_revision=8 if changed else 7, is_user_modified=changed)
    if changed:
        leaf.update(recognized_cost_code="01-00-0020", scope_cost_code="01-00-0020",
                    recognized_cost_code_description="Framing Material")
    data["flows"] = [leaf]
    revision = 10 if changed else 9
    bundle = pack_project_facts(data, org_id="local", project_id="project-1", revision=revision,
        component_revisions=original["component_revisions"],
        presentation_context=original["presentation_context"])
    def args():
        return dict(expected_hash=project_facts_content_hash(bundle), expected_org_id="local", expected_project_id="project-1")
    native = build_project_view_native(bundle, "cost_code", **args())
    normalized = normalize_runtime_snapshot("cost_code", native)
    fields = ("entity_type", "entity_id", "row_revision", "field_revisions", "editable_fields", "field_mutations", "row_actions")
    bundle["authority"]["cost_code"] = {
        row["row_key"]: {key: row[key] for key in fields} for row in normalized["rows"]}
    payload = materialize_project_view(bundle, "cost_code", **args())
    envelope = _Envelope(_Manifest(scope, str(revision), canonical_snapshot_content_hash(payload), revision), payload)
    object.__setattr__(envelope, "source_manifest", SimpleNamespace(
        scope=_Scope("acct", "local", "project-1", "project_facts"), revision=str(revision),
        event_sequence=revision, content_hash=project_facts_content_hash(bundle)))
    return envelope


@pytest.mark.parametrize("source_key", ["speed_lark", "payment_lark", "ramp"])
@pytest.mark.parametrize("error_kind", ["tls", "pending"])
def test_cost_code_edit_after_failed_refresh_replaces_old_leaf(loaded_window, qapp, source_key, error_kind):
    from costflow.services.cloud_runtime import CloudRuntimeError

    window = loaded_window
    scope = _Scope("acct", "local", "project-1", "cost_code")
    initial = _cost_code_envelope(scope, source_key, changed=False)
    fresh = _cost_code_envelope(scope, source_key, changed=True)

    class Runtime(_Runtime):
        fail_refresh = True
        failed_refresh = False
        def load_authoritative_snapshot(self, requested_scope):
            if self.mutations and self.fail_refresh:
                self.failed_refresh = True
                error = CloudRuntimeError("TLS unexpected EOF" if error_kind == "tls" else "Results are being published")
                error.status_code, error.code = (0, "transport_error") if error_kind == "tls" else (503, "runtime_snapshot_pending")
                raise error
            return super().load_authoritative_snapshot(requested_scope)

        def submit_mutation(self, command):
            self.mutations.append(command)
            self.envelopes["cost_code"] = fresh
            payload = {"org_id": "local", "revision": 8, "is_deleted": 0,
                "invalidation": {"global": False, "project_ids": ["project-1"]},
                "row_id": "leaf-labor-1", "record_id": 101, "record_key": "record-labor",
                "is_user_modified": 1, "recognized_cost_code": command.payload["new_value"]}
            return SimpleNamespace(revision="8", payload=payload,
                content_hash=canonical_content_hash(payload), event_sequence=10)

    runtime = Runtime({"cost_code": initial})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="local",
        project_id="project-1", authorized_project_ids=("project-1",),
        scope_factory=_Scope, mutation_factory=MutationCommand)
    window._v2_view_mode = ViewMode.COST_CODE
    window._v2_schedule_cloud_read_recovery = lambda *_args, **_kwargs: None
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None), window.lbl_table_hint.text()
    model = window._v2_dyn_grid.grid_model()
    def leaf_rows():
        return [row for row in model.rows() if not row.is_group]
    assert len(leaf_rows()) == 1
    before = leaf_rows()[0].row_id
    index = model.index(model.row_for_id(before), next(i for i, col in enumerate(model.columns())
        if col.key == "recognized_cost_code"))
    assert model.setData(index, "01-00-0020", Qt.ItemDataRole.EditRole)
    assert _wait_until(qapp, lambda: runtime.failed_refresh
        and window.__dict__.get("_v2_cloud_loading_scope") is None), window.lbl_table_hint.text()
    assert window.lbl_table_hint.text()
    runtime.fail_refresh = False
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None and window._v2_cloud_snapshot.revision == "10"), window.lbl_table_hint.text()
    assert len(leaf_rows()) == 1, [(row.row_id, row.cells) for row in model.rows()]
    assert leaf_rows()[0].row_id != before
    assert leaf_rows()[0].cells["recognized_cost_code"].startswith("01-00-0020")
    assert leaf_rows()[0].cells["sw_cost_code"].startswith("01-00-0010")


@pytest.mark.parametrize("source_key", ["speed_lark", "payment_lark", "ramp"])
@pytest.mark.parametrize("grouped", [False, True])
def test_recognized_code_edit_replaces_old_group_leaf(loaded_window, qapp, source_key, grouped):
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    details = [{
        "row_id": "leaf-1", "record_id": 7, "record_key": "record-1",
        "source_key": source_key, "row_kind": "detail", "level": 3,
        "recognized_project_id": "project", "project_ids": ["project"],
        "recognized_project_name": "Project", "project_name": "Project",
        "recognized_cost_code": "01-00-0000", "cost_code": "01-00-0000",
        "recognized_cost_code_state": "confirmed", "row_revision": 1,
        "split_amount": 575, "flow_amount": 575,
    }]

    class Runtime(_Runtime):
        def submit_mutation(self, command):
            self.mutations.append(command)
            updated = copy.deepcopy(details)
            updated[0].update(recognized_cost_code=command.payload["new_value"],
                              recognized_cost_code_state="user", row_revision=2)
            self.envelopes["flow"] = _editable_recognized_project_envelope(
                scope, details=updated, revision="r2", sequence=8)
            payload = {"org_id": "org", "revision": 2, "is_deleted": 0,
                "invalidation": {"global": False, "project_ids": ["project"]},
                "row_id": "leaf-1", "record_id": 7, "record_key": "record-1",
                "is_user_modified": 1, "recognized_cost_code": command.payload["new_value"]}
            return SimpleNamespace(revision="2", payload=payload,
                content_hash=canonical_content_hash(payload), event_sequence=8)

    runtime = Runtime({"flow": _editable_recognized_project_envelope(scope, details=details)})
    window._v2_flow_group_by_cost_code = grouped
    window._v2_hide_split_rows = False
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org",
        project_id="project", authorized_project_ids=("project",),
        scope_factory=_Scope, mutation_factory=MutationCommand)
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    model = window._v2_dyn_grid.grid_model()

    def leaf_rows():
        return [row for row in model.rows() if not row.is_group]

    assert len(leaf_rows()) == 1
    row_id = leaf_rows()[0].row_id
    index = model.index(model.row_for_id(row_id), next(i for i, col in enumerate(model.columns())
        if col.key == "recognized_cost_code"))
    assert model.setData(index, "02-00-0000", Qt.ItemDataRole.EditRole)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot.revision == "flow:r2"), (window.lbl_table_hint.text(), window.__dict__.get("_v2_cloud_last_mutation_error"))
    assert len(runtime.mutations) == 1
    assert len(leaf_rows()) == 1, [(row.row_id, row.cells) for row in model.rows()]
    assert leaf_rows()[0].raw_cells.get("_canonical_row_id", leaf_rows()[0].row_id) == "leaf-1"
    assert leaf_rows()[0].cells["recognized_cost_code"].startswith("02-00-0000")
    window._v2_on_flow_group_cost_toggled(not grouped)
    window._v2_on_flow_group_cost_toggled(grouped)
    qapp.processEvents()
    assert len(leaf_rows()) == 1
    assert leaf_rows()[0].cells["recognized_cost_code"].startswith("02-00-0000")
