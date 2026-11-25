"""Subject-derived first-level amounts and ratios, including visible totals."""

import pytest

from costflow.services.cost_summary_detail import (
    FIELDS,
    build_cost_summary_detail,
    financial_values,
)
from costflow.views.grid_columns import ViewMode, visible_columns
from costflow.views.presenter import GridRow, build_footer_row


def _scope():
    return {"project_financial_rows": [{"values": {"summary_budget_amount": 400, "summary_dynamic_cost": 460}}],
            "entries": {"01": {"level": 1}, "02": {"level": 1}, "01-01": {"level": 2}},
            "facts": {"01": {"budget_amount": 100, "dynamic_amount": 120},
                      "02": {"budget_amount": 300, "dynamic_amount": 330},
                      "01-01": {"budget_amount": 100, "dynamic_amount": 120}}}


def test_top_level_totals_keep_unclassified_and_recompute_filtered_ratios():
    rows = build_cost_summary_detail(_scope(), {"main_living_area": 80, "adu_living_area": 20,
                                               "main_garage_area": 25})
    assert len(rows) == 3 and rows[-1]["values"]["unclassified"]
    assert rows[-1]["values"]["csd_cost"] == 10
    grids = [GridRow(row_id=row["row_key"], record_id=-1, level=0, raw_cells=row["values"]) for row in rows]
    columns = visible_columns(ViewMode.COST_SUMMARY_DETAIL)
    assert tuple(column.key for column in columns) == FIELDS
    footer = build_footer_row(grids, columns, ViewMode.COST_SUMMARY_DETAIL)
    assert footer.raw_cells["csd_cost"] == 460
    assert footer.raw_cells["csd_rate"] == .15  # Not the sum of 20% and 10%.
    assert footer.raw_cells["csd_building_cost"] == 3.68
    assert footer.raw_cells["csd_living_difference"] == .6
    filtered = build_footer_row(grids[:1], columns, ViewMode.COST_SUMMARY_DETAIL)
    assert filtered.raw_cells["csd_rate"] == .2
    assert filtered.raw_cells["csd_building_cost"] == .96


def test_original_name_detail_preserves_amounts_and_binds_page_to_profile(monkeypatch):
    from business_api import analysis_projections as reader
    from business_api.read_models import InvalidReadModelCursor

    profile = {"main_living_area": 100, "revision": 7}
    monkeypatch.setattr(reader, "_metadata", lambda *args, **kwargs: {
        "component_revisions": {"project_rollup": 12}, "generated_at": "2026-11-25"})
    monkeypatch.setattr(reader, "_load_cost_scope", lambda *args, **kwargs: _scope())
    def page(cursor=""):
        return reader.read_analysis_projection(
            lambda statement, parameters: [dict(profile)], org_id="org", view_key="cost_summary_detail",
            project_ids=("raw:Original project",), limit=2, cursor=cursor)
    first = page()
    last = page(first["next_cursor"])
    assert first["has_more"] and not last["has_more"]
    assert first["rows"] + last["rows"] == build_cost_summary_detail(_scope(), profile)
    profile["revision"] += 1
    with pytest.raises(InvalidReadModelCursor):
        page(first["next_cursor"])


def test_zero_denominators_refund_and_invalid_number():
    values = financial_values(0, -12, 0, -1)
    assert values["csd_difference"] == -12
    assert values["csd_rate"] is None and values["csd_building_cost"] is None
    assert values["csd_living_cost"] is None
    with pytest.raises(ValueError, match="finite"):
        financial_values(100, "NaN", 1, 1)


def test_real_summary_detail_view_entry_renders_twelve_columns(loaded_window, qapp):
    from tests.test_cloud_view_authority import (
        _Envelope,
        _hash,
        _Manifest,
        _payload,
        _row,
        _Runtime,
        _Scope,
        _wait_until,
    )

    scope = _Scope("acct", "org", "project", "cost_summary_detail")
    rows = build_cost_summary_detail(_scope(), {})
    payload = _payload(scope, rows=[_row(row["row_key"], values=row["values"]) for row in rows])
    runtime = _Runtime({scope.view_key: _Envelope(_Manifest(scope, "detail:1", _hash(payload), 7), payload)})
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY_DETAIL)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    grid_rows, _, _ = window._v2_cloud_grid_rows_with_metadata(
        window._v2_cloud_snapshot, ViewMode.COST_SUMMARY_DETAIL, hidden_keys=set())
    columns = visible_columns(ViewMode.COST_SUMMARY_DETAIL)
    assert tuple(column.key for column in columns) == FIELDS
    assert grid_rows[0].cells["csd_building_cost"] == "—"
    assert grid_rows[-1].cells["csd_code"]
    assert not any(row["editable_fields"] for row in payload["rows"])
    from costflow.views.shell.narrow_view_menu import NarrowViewMenu

    menu = NarrowViewMenu()
    menu.set_scope_label("Project")
    button = next(button for button, key, _ in menu._rows if key == "cost_summary_detail:")
    assert not button.isHidden()
    menu.set_scope_label("All", template_key="nav.all_projects")
    assert button.isHidden()
    menu.close()
    assert _wait_until(qapp, lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers))
