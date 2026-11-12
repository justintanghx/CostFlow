"""Money provenance is per field; a note cannot freeze automatic money."""
import pytest

from business_api.manual_source_amounts import amount_origin, edited_overrides, effective_amount


@pytest.fixture(autouse=True)
def money_unit_enabled(monkeypatch):
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")


def test_note_edit_keeps_automatic_amount_following_new_source():
    row = {"is_user_modified": 0, "leaf_overrides_json": "{}", "split_amount": 2000}
    overrides = edited_overrides(row, "remark")
    edited = {**row, "is_user_modified": 1, "leaf_overrides_json": overrides}
    assert amount_origin(edited) == "auto"
    assert effective_amount(10000, 2000, amount_origin(edited)) == 10000
    overrides = edited_overrides(edited, "split_amount")
    edited["leaf_overrides_json"] = overrides
    assert effective_amount(10000, 13000, amount_origin(edited)) == 13000
    assert amount_origin({"is_user_modified": 1}) == "legacy_unknown"


def test_manual_split_difference_is_visible_without_redistributing_money():
    from business_api.manual_source_amounts import split_difference
    from costflow.services.runtime_presentation import normalize_runtime_presentation_row

    original_splits = [800, 1200]
    assert split_difference(10000, original_splits) == ("10000.00", "2000.00", "8000.00")
    assert original_splits == [800, 1200]
    fields, _ = normalize_runtime_presentation_row("flow", row_key="leaf", raw={}, values={
        "warning_flags": ["split_amount_total_mismatch", "manual_split_total_mismatch:10000.00:2000.00:8000.00"],
        "split_amount": 800})
    tip = fields["tooltips"]["split_amount"]
    assert tip["params"] == {"flow_amount": "10000.00", "split_total": "2000.00", "difference": "8000.00"}


def test_projection_keeps_both_manual_children_and_publishes_new_total_difference():
    from dataclasses import replace

    from business_api.flow_leaf_projection import (
        FlowLeafProjectionRow,
        annotate_manual_source_amounts,
    )

    leaf = FlowLeafProjectionRow(org_id="local", source_key="speed_lark", record_key="parent",
        record_id=42, row_id="42-L3-1", parent_row_id="42-L1", level=3, sort_order=1,
        is_leaf=True, project_name="A", cost_code="08", recognized_project_id="a",
        recognized_project_state="user", recognized_project_name="A", recognized_cost_code="08",
        recognized_cost_code_state="user", recognized_cost_code_desc="Work", split_amount=800,
        split_basis="manual", warning_flags=(), is_user_modified=True, source_batch_id="batch",
        output_revision=4, amount_origin="manual")
    result = annotate_manual_source_amounts([leaf, replace(leaf, row_id="42-L3-2", split_amount=1200)], 10000)
    assert [row.split_amount for row in result] == [800, 1200]
    assert all("manual_split_total_mismatch:10000.00:2000.00:8000.00" in row.warning_flags for row in result)
    edited = annotate_manual_source_amounts([replace(result[0], split_amount=1800), result[1]], 10000)
    assert [row.split_amount for row in edited] == [1800, 1200]
    assert all("manual_split_total_mismatch:10000.00:3000.00:7000.00" in row.warning_flags for row in edited)
    assert all("manual_split_total_mismatch:10000.00:2000.00:8000.00" not in row.warning_flags for row in edited)
    aligned = annotate_manual_source_amounts([replace(edited[0], split_amount=8800), edited[1]], 10000)
    assert all("split_amount_total_mismatch" not in row.warning_flags for row in aligned)
    restored = annotate_manual_source_amounts(result, 2000)
    assert all(not any(flag.startswith("manual_split_total_mismatch:") for flag in row.warning_flags) for row in restored)


def test_amount_edit_uses_record_publication_instead_of_one_leaf_delta(monkeypatch):
    from types import SimpleNamespace

    from business_api.financial_edit import scalar_edit_enabled

    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")
    body = SimpleNamespace(entity_type="split_row", operation="update", field_key="split_amount",
                           payload={"field_key": "split_amount", "new_value": 3000})
    assert not scalar_edit_enabled(body)
    body.field_key = "remark"
    body.payload = {"field_key": "remark", "new_value": "note"}
    assert scalar_edit_enabled(body)
    monkeypatch.delenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED")
    body.field_key = "split_amount"
    body.payload = {"field_key": "split_amount", "new_value": 3000}
    assert scalar_edit_enabled(body)
    off = {"is_user_modified": 1, "leaf_overrides_json": {"__amount_origin_v1": "auto"}}
    assert amount_origin(off) == "legacy_unknown"
    assert effective_amount(10000, 2000, "auto") == 2000
    assert "__amount_origin_v1" not in edited_overrides(off, "split_amount")


def test_scalar_note_edit_reads_derived_provenance_without_a_database_column(monkeypatch):
    from dataclasses import asdict
    from types import SimpleNamespace

    import pytest

    from business_api import dependency_scopes, financial_edit, vendor_supplier_jobs
    from business_api.dependency_scopes import DependencyScope, ScopeGuard
    from business_api.flow_leaf_projection import FlowLeafProjectionRow

    leaf = FlowLeafProjectionRow(org_id="local", source_key="speed_lark", record_key="parent",
        record_id=42, row_id="42-L3-1", parent_row_id="42-L1", level=3, sort_order=1,
        is_leaf=True, project_name="A", cost_code="08", recognized_project_id="a",
        recognized_project_state="user", recognized_project_name="A", recognized_cost_code="08",
        recognized_cost_code_state="confirmed", recognized_cost_code_desc="Work", split_amount=10000,
        split_basis="manual", warning_flags=(), is_user_modified=True, source_batch_id="batch",
        output_revision=4)
    # A note-only edit does not imply a protected manual cost-code decision.
    persisted = asdict(leaf)
    persisted.pop("amount_origin")  # This is derived from split_rows, never a projection-table column.
    manual = {**persisted, "revision": 6, "is_deleted": 0, "split_amount": 2000,
              "leaf_overrides_json": {"__amount_origin_v1": "auto"}}
    scope = DependencyScope(source_records=((leaf.source_key, leaf.record_key),))
    guard = ScopeGuard(scope, (), 1, 1)

    class Cursor:
        connection = SimpleNamespace(_costflow_dependency_scope=(1, scope, True))

        def __init__(self):
            self.results = iter((persisted, manual, {"row_id": leaf.row_id}))
            self.update = None

        async def execute(self, sql, params):
            if sql.startswith("update business_flow_projection_leaf_rows"):
                self.update = params

        async def fetchone(self):
            return next(self.results)

    async def no_io(*args, **kwargs):
        return None

    async def read_after(*args, **kwargs):
        return {"row_id": leaf.row_id, "output_revision": 5}

    monkeypatch.setattr(dependency_scopes, "validate_projection_scope", no_io)
    monkeypatch.setattr(vendor_supplier_jobs, "advance_scalar_leaf_vendor_binding", no_io)
    monkeypatch.setattr(financial_edit, "read_financial_edit_leaf", read_after)
    for origin, expected in (("auto", 10000), ("manual", 2000), ("legacy_unknown", 2000)):
        manual["leaf_overrides_json"]["__amount_origin_v1"] = origin
        cur = Cursor()
        call = financial_edit.write_projected_leaf_edit(cur, before=persisted, field="remark",
            expected_manual_revision=6, output_revision=5, guard=guard)
        # Every await completes inline: this verifies SQL inputs, not PostgreSQL execution.
        with pytest.raises(StopIteration) as completed:
            call.send(None)
        assert completed.value.value["output_revision"] == 5
        assert cur.update[6] == expected
