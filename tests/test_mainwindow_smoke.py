"""End-to-end smoke tests for the ``MainWindow`` orchestration shell.

These run headless (offscreen Qt, dialogs mocked) and exercise the main user
flow without any browser/network: construct -> load workbook -> filter by
project -> switch view mode -> edit a cell and undo.

They are the regression safety net for the refactor. If a wave breaks wiring
between ``CostFlow.py`` and the ``costflow`` package, one of these fails.
"""

from __future__ import annotations

from costflow.views.grid_columns import ViewMode


def _grid_rows(window):
    return window._v2_dyn_grid.grid_model().rows()


def _record_rows(window):
    return [
        r
        for r in _grid_rows(window)
        if not getattr(r, "is_group", False) and getattr(r, "record_id", -1) >= 0
    ]


def _select_projects(window, projects):
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters()


def test_import_costflow_module():
    import CostFlow
    from costflow.app.main_window import MainWindow as CanonicalMainWindow

    # The thin launcher must re-export the canonical MainWindow (no divergent copy)
    # so "python CostFlow.py" and CostFlow.MainWindow keep working after the move.
    assert hasattr(CostFlow, "MainWindow")
    assert CostFlow.MainWindow is CanonicalMainWindow


def test_construct_main_window(main_window):
    assert main_window._v2_dyn_grid is not None
    assert main_window._v2_view_mode == ViewMode.FLOW
    assert main_window._costflow_db is not None


def test_load_populates_records_and_legacy_bridge(loaded_window):
    window = loaded_window
    # Five synthetic rows, all with a non-empty Request No., should load.
    assert len(window._costflow_records) == 5
    # The legacy dict bridge mirrors every record one-to-one.
    assert len(window.all_records) == 5
    by_request = {r.get("request_no"): r for r in window._costflow_records}
    ramp = by_request["RMP-001"]
    legacy_ramp = window._record_to_legacy_dict(ramp)
    assert legacy_ramp["source_type"] == "Ramp"
    assert legacy_ramp["status_text"] == "Ramp"


def test_project_filter_renders_grid_rows(loaded_window, sample_projects):
    window = loaded_window
    # With no project selected the grid is intentionally empty (select-hint).
    assert _record_rows(window) == []

    _select_projects(window, sample_projects)
    rows = _record_rows(window)
    assert rows, "selecting projects should surface record rows in the grid"


def test_view_mode_switch_round_trip(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    assert window._v2_view_mode == ViewMode.COST_SUMMARY

    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert window._v2_view_mode == ViewMode.FLOW
    assert _record_rows(window), "flow view should still render rows after switching back"


def test_cell_edit_and_undo(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)

    target = _record_rows(window)[0]
    record = window._record_by_id(target.record_id)
    original = record.get("remark")

    window._v2_on_cell_edited(target.row_id, "remark", original, "AUTOTEST_REMARK")
    assert record.get("remark") == "AUTOTEST_REMARK"
    assert window._v2_undo_stack.count() == 1

    window._v2_undo_stack.undo()
    assert record.get("remark") == original
