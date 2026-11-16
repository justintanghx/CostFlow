from copy import deepcopy
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt

from costflow.app.controllers.edit_history import PersonalEditHistory
from costflow.services.cloud_runtime import CloudRuntimeError
from costflow.services.edit_history_pending import PendingHistoryStore
from tests.test_cloud_view_authority import (
    _editable_recognized_project_envelope,
    _pending_leaf_edit_window,
    _wait_until,
)


@pytest.mark.parametrize("case", ["independent", "same_record", "permission", "retry", "discard", "save_failure"])
def test_confirmed_manual_failure_does_not_block_independent_manual_remark(loaded_window, qapp, tmp_path, case, monkeypatch):
    w = loaded_window
    r, scope, model, cell, _ = _pending_leaf_edit_window(w, qapp)
    details = deepcopy(r.details)
    for row in details:
        row["is_user_modified"] = True
    r.fresh = _editable_recognized_project_envelope(scope, details=details, revision="manual-r1", sequence=7)
    assert w._v2_request_authoritative_view(preserve_verified_surface=True)
    assert _wait_until(qapp, lambda: w._v2_cloud_loading_scope is None)
    r.ensure_session_ready = lambda: SimpleNamespace(active=True)
    r.get_edit_history = lambda **kw: {"revision": 1, "undo": [], "redo": []}
    r.get_mutation_receipt = lambda *a, **kw: {"state": "unknown", "results": ()}
    submit = r.submit_mutation
    r.submit_mutation = lambda command, **kw: submit(command)
    store = PendingHistoryStore(tmp_path)
    h = PersonalEditHistory(w, store=store)
    w._v2_undo_stack = h
    h.refresh()
    assert _wait_until(qapp, lambda: h.worker is None)
    failure = CloudRuntimeError("Synthetic concurrent revision")
    failure.code, failure.status_code = "revision_conflict", 409
    r.failure = failure
    w._v2_cloud_conflict_resolver = lambda *args: "cancel"
    assert model.setData(cell("leaf-a", "remark"), "failed text")
    assert _wait_until(qapp, lambda: len(r.mutations) == 1 and w._v2_cloud_active_mutation is None and w._v2_cloud_loading_scope is None)
    failed_id = r.mutations[0].idempotency_key
    assert model.data(cell("leaf-a", "remark")) == "failed text"
    details[0].update(row_revision=3, remark="remote value")
    r.fresh = _editable_recognized_project_envelope(scope, details=details, revision="manual-r3", sequence=9)
    assert w._v2_request_authoritative_view(preserve_verified_surface=True)
    assert _wait_until(qapp, lambda: w._v2_cloud_loading_scope is None)
    assert str(w._v2_cloud_row_metadata["leaf-a"]["row_revision"]) == "3", {"snapshot": repr(w._v2_cloud_snapshot), "meta": w._v2_cloud_row_metadata["leaf-a"]}
    assert model.data(cell("leaf-a", "remark")) == "failed text"
    assert any(x["id"] == failed_id and x["status"] == "failed" for x in store.drafts(("org", "acct")))
    r.failure = None
    target = "leaf-a-sibling" if case == "same_record" else "leaf-b"
    if case == "permission":
        contract = w._v2_leaf_edit_contract
        w._v2_leaf_edit_contract = lambda row, field: None if row.row_id == "leaf-b" else contract(row, field)
        w._v2_update_cloud_grid_editability()
    if case in {"same_record", "permission"}:
        assert not model.flags(cell(target, "remark")) & Qt.ItemFlag.ItemIsEditable, {"contract": w._v2_leaf_edit_contract(model.rows()[model.row_for_id(target)], "remark"), "exceptions": model._pending_editable_cells, "proof": w.__dict__.get("_v2_manual_remark_verified_read"), "failures": w.__dict__.get("_v2_isolated_failed_leaf_inputs"), "meta": w._v2_cloud_row_metadata.get(target)}
        assert not model.setData(cell(target, "remark"), "independent")
        assert len(r.mutations) == 1
        return
    assert model.flags(cell(target, "remark")) & Qt.ItemFlag.ItemIsEditable
    details[2].update(row_revision=2, remark="independent")
    r.fresh = _editable_recognized_project_envelope(scope, details=details, revision="manual-r4", sequence=10)
    assert model.setData(cell(target, "remark"), "independent")
    assert _wait_until(qapp, lambda: len(r.mutations) == 2 and w._v2_cloud_active_mutation is None and w._v2_cloud_loading_scope is None)
    assert str(w._v2_cloud_row_metadata["leaf-b"]["row_revision"]) == "2"
    assert [x.entity_id for x in r.mutations] == ["leaf-a", "leaf-b"]
    assert r.mutations[1].expected_revision == "1"
    assert r.mutations[1].idempotency_key != failed_id
    w._v2_overlay_leaf_edit_values()
    assert model.data(cell("leaf-a", "remark")) == "failed text"
    assert any(x["id"] == failed_id and x["status"] == "failed" for x in store.drafts(("org", "acct")))

    if case in {"retry", "discard", "save_failure"}:
        assert model.flags(cell("leaf-a", "remark")) & Qt.ItemFlag.ItemIsEditable
        if case == "save_failure":
            def fail_save(*args, **kwargs):
                raise OSError("synthetic durable retry failure")
            monkeypatch.setattr(store, "save_draft", fail_save)
            monkeypatch.setattr(store, "resolve_failed_leaf", fail_save)
        value = "remote value" if case == "discard" else "retry text"
        assert model.setData(cell("leaf-a", "remark"), value)
        if case == "retry":
            assert _wait_until(qapp, lambda: len(r.mutations) == 3 and w._v2_cloud_active_mutation is None)
            assert r.mutations[-1].entity_id == "leaf-a"
            assert r.mutations[-1].idempotency_key != failed_id
            assert r.mutations[-1].expected_revision == "3"
        else:
            assert len(r.mutations) == 2
        if case == "save_failure":
            assert any(x["id"] == failed_id and x["status"] == "failed" for x in store.drafts(("org", "acct")))
            assert any(x["context"]["proposed_value"] == "retry text" for x in w._v2_cloud_unsaved_edits.values())
        elif case == "discard":
            assert model.data(cell("leaf-a", "remark")) == "remote value"
