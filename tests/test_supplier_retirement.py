"""Retirement retains master choices, ambiguity and previously attributed costs."""

from dataclasses import replace

from business_api.flow_leaf_projection import FlowLeafProjectionRow
from costflow.services.retained_recognition import (
    apply_retained_recognition,
    recognition_input_hash,
)
from costflow.services.supplier_retirement import plan_supplier_retirement, retired_code_defaults
from tests.test_supplier_scope_codes import _index


def test_worker_merge_preserves_manual_supplier_scope_and_records_conflicts():
    masters = [{"vendor_id": "A", "vendor_name": "E Rivas Plumbing, Inc.", "scope_of_work": "Plumbing",
                "scope_cost_codes": "22-00-0000", "scope_codes_manual": True}]
    workers = [{"id": "one", "worker_name": "E.Rivas plumb", "labor_trade": "Electrical", "scope_cost_code": "26-00-0000"},
               {"id": "two", "worker_name": "Other Worker", "labor_trade": "Framing", "scope_cost_code": "006-1110"},
               {"id": "three", "worker_name": "Other Worker", "labor_trade": "Electrical", "scope_cost_code": "26-00-0000"},
               {"id": "deleted", "worker_name": "Gone", "is_deleted": 1}]
    result = plan_supplier_retirement(workers, masters, _index())
    rows = {row["vendor_id"]: row for row in result["suppliers"]}
    assert rows["A"]["scope_of_work"] == "Plumbing"
    assert rows["A"]["scope_cost_codes"] == "22-00-0000"
    assert result["issues"][0]["conflicts"] == ["scope_of_work", "scope_cost_codes"]
    other = rows[result["links"]["two"]]
    assert result["links"]["two"] == result["links"]["three"]
    assert set(other["scope_cost_codes"].split("; ")) == {"06-11-0010", "26-00-0000"}
    assert other["vendor_number"] == "" and other["is_supplemental"]
    assert "deleted" not in result["links"] and "retirement_notes" not in masters[0]


def test_explicit_empty_default_and_invalid_legacy_code_are_not_silently_replaced():
    master = {"vendor_id": "A", "vendor_name": "Worker", "scope_cost_codes": "", "scope_codes_manual": True}
    workers = [{"id": "a", "worker_name": "Worker", "scope_cost_code": "26-00-0000"},
               {"id": "b", "worker_name": "Unmatched", "scope_cost_code": "99-99-9999"}]
    result = plan_supplier_retirement(workers, [master], _index())
    assert result["suppliers"][0]["scope_cost_codes"] == ""
    assert {issue["conflicts"][0] for issue in result["issues"]} == {"scope_cost_codes", "unknown_cost_code"}


def test_retired_defaults_do_not_extend_to_ambiguous_or_unmatched_names():
    suppliers = [{"vendor_id": "A", "vendor_name": "A"}, {"vendor_id": "B", "vendor_name": "Duplicate"},
                 {"vendor_id": "C", "vendor_name": "Duplicate"}]
    workers = [{"id": "one", "worker_name": "A", "scope_cost_code": "26-00-0000"},
               {"id": "two", "worker_name": "Duplicate", "scope_cost_code": "22-00-0000"}]
    assert retired_code_defaults(workers, suppliers, _index()) == {"a": "26-00-0000"}
    workers.append({"id": "three", "worker_name": "A", "scope_cost_code": "22-00-0000"})
    assert retired_code_defaults(workers, suppliers, _index()) == {}


def test_saved_code_survives_amount_refresh_but_never_new_inputs_or_manual_clear():
    source = {"source_key": "payment_lark", "record_key": "one", "payee": "A", "amount": "100"}
    row = FlowLeafProjectionRow(org_id="local", source_key="payment_lark", record_key="one", record_id=1,
        row_id="leaf", parent_row_id=None, level=0, sort_order=0, is_leaf=True, project_name="Project", cost_code="",
        recognized_project_id="project", recognized_project_state="confirmed", recognized_project_name="Project",
        recognized_cost_code="", recognized_cost_code_state="unmatched", recognized_cost_code_desc="", split_amount=100,
        split_basis="", warning_flags=(), is_user_modified=False, source_batch_id="", output_revision=1)
    source["_retained_recognition"] = {"leaf": {"input_hash": recognition_input_hash(source),
        "project_id": "project", "cost_code": "26-00-0000"}}
    refreshed = apply_retained_recognition(dict(source, amount="120"), [replace(row, split_amount=120)], cost_code_index=_index())[0]
    assert refreshed.recognized_cost_code == "26-00-0000" and refreshed.split_amount == 120
    assert apply_retained_recognition(dict(source, payee="B"), [row], cost_code_index=_index()) == [row]
    manual = replace(row, recognized_cost_code_state="user")
    assert apply_retained_recognition(source, [manual], cost_code_index=_index()) == [manual]
    new = replace(row, recognized_cost_code="22-00-0000")
    assert apply_retained_recognition(source, [new], cost_code_index=_index()) == [new]
    assert apply_retained_recognition(source, [replace(row, row_id="new")], cost_code_index=_index())[0].recognized_cost_code == ""

def test_retirement_conflicts_are_visible_in_global_and_project_suppliers():
    from business_api.analysis_projections import _supplier_row
    from business_api.runtime_snapshots import normalize_runtime_snapshot
    from costflow import ui_colors

    notes = [{"worker_name": "E.Rivas plumb", "labor_trade": "Electrical", "cost_code": "26-00-0000",
              "conflicts": ["scope_cost_codes"]}]
    global_row = {"row_key": "supplier:master:A", "vendor_uid": "A", "vendor_name": "E Rivas Plumbing, Inc.", "scope_of_work": "Plumbing",
                  "scope_cost_codes": "22-00-0000", "revision": 1, "retirement_notes": notes}
    project_row = _supplier_row({"group_key": "master:A", "vendor_id": "A", "vendor_name": "E Rivas Plumbing, Inc.",
                                "vendor_scope_cost_codes": "22-00-0000", "retirement_notes": notes, "split_amount": 123})
    for row in (global_row, project_row):
        payload = normalize_runtime_snapshot("supplier", {"rows": [row]})
        values = payload["rows"][0]
        assert values["cell_backgrounds"]["supplier_name"] == ui_colors.RECOGNITION_UNMATCHED
        hint = values["tooltips"]["vendor_scope_cost_codes"]
        assert hint["message_key"] == "grid.tooltip.supplier.retirement_conflict"
        assert "26-00-0000" in hint["params"]["details"]


def test_retired_worker_endpoint_reports_removed_feature_after_authentication():
    from tests.test_business_api_runtime_events import InMemoryChangeEventStore, _client, _headers

    with _client(InMemoryChangeEventStore()) as client:
        response = client.get("/read-models/worker-roster", headers=_headers())
        assert response.status_code == 410
        assert response.json()["code"] == "feature_retired"
        assert client.get("/read-models/worker-roster", headers={key: value for key, value in _headers().items() if key != "Authorization"}).status_code == 401
