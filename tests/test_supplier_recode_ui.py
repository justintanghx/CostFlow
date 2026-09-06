"""Real toolbar entry includes off-process rows and only confirmed suppliers."""

from copy import deepcopy

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMessageBox

from costflow.services.cloud_runtime import MutationCommand
from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import (
    _editable_cost_code_split_envelope,
    _Envelope,
    _hash,
    _Manifest,
    _payload,
    _row,
    _Runtime,
    _Scope,
    _wait_until,
)


def test_supplier_preview_entry_groups_flow_and_off_process_then_submits_once(loaded_window, qapp, monkeypatch):
    failures = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: failures.append(args))
    envelopes = {}
    for mode in ("cost_code", "supplier"):
        scope = _Scope("acct", "org", "project", mode)
        if mode == "cost_code":
            rows = []
            for index, entity in enumerate(("split_row", "off_process_cost")):
                rows.append(_row(f"cost-{index}", entity_type=entity, entity_id=f"entity-{index}", row_revision="1",
                    values={"row_kind": "detail", "vendor_id": "A", "recognized_vendor_name": "Supplier A",
                            "recognized_cost_code": "01-00-0000", "flow_cost_code": "01-00-0000" if index == 0 else "",
                            "is_off_process": index == 1, "project_id": "project", "record_id": 901 + index},
                    editable_fields=("recognized_cost_code",), field_mutations={"recognized_cost_code": {
                        "operation": "update" if index == 0 else "upsert", "entity_type": entity, "entity_id": f"entity-{index}",
                        "field_key": "recognized_cost_code", "revision_scope": "row",
                        "payload": {"project_id": "project", "field_key": "recognized_cost_code" if index == 0 else "cost_code"},
                    }}))
            template = _editable_cost_code_split_envelope(scope).payload["rows"]
            for row in rows:
                for key in ("source_key", "record_key", "level", "cost_code_level", "parent_row_key",
                            "merge_group", "shared_columns", "span_overrides"):
                    row[key] = deepcopy(template[1][key])
                    row["values"][key] = deepcopy(template[1][key])
                row["record_key"] = row["values"]["record_key"] = row["row_key"]
            rows.insert(0, deepcopy(template[0]))
        else:
            rows = [_row("supplier-A", values={"vendor_id": "A", "vendor_name": "Supplier A",
                        "vendor_scope_cost_codes": "02-00-0000; 03-00-0000"})]
        payload = _payload(scope, rows=rows)
        payload["projection_revision"] = "project-analysis:1"
        if mode == "cost_code":
            payload["candidate_sources"] = {"cost_code_dict": {"state": "ready", "revision": "1", "options": [
                {"label": "02-00-0000 Site", "value": "02-00-0000"},
                {"label": "03-00-0000 Concrete", "value": "03-00-0000"}]}}
        envelopes[mode] = _Envelope(_Manifest(scope, mode + ":1", _hash(payload), 7), payload)
        from costflow.services.cloud_view_authority import validate_view_snapshot

        validate_view_snapshot(envelopes[mode], expected_scope=scope)
    runtime = _Runtime(envelopes)
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope, mutation_factory=MutationCommand)
    window._v2_view_mode = ViewMode.COST_CODE
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    window._v2_top_toolbar.btn_supplier_recode.click()
    assert _wait_until(qapp, lambda: window.__dict__.get("_v2_supplier_recode_dialog") is not None), failures
    dialog = window._v2_supplier_recode_dialog
    assert not failures
    assert len(dialog.groups) == 1 and dialog.groups[0]["off_process_count"] == 1
    assert dialog.proposals[0].currentText() == ""  # Never pick the first ambiguous candidate.
    dialog.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    dialog._confirm()
    assert not runtime.mutations and dialog.status_label.text()
    dialog.proposals[0].setCurrentText("03-00-0000")
    dialog._confirm()
    assert _wait_until(qapp, lambda: len(runtime.mutation_batches) == 1)
    commands = runtime.mutation_batches[0]
    assert {command.entity_type for command in commands} == {"split_row", "off_process_cost"}
    assert [command.payload["new_value"] for command in commands] == ["03-00-0000"] * 2
    assert all(command.entity_type != "vendor_master" for command in commands)
    assert _wait_until(qapp, lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers))
