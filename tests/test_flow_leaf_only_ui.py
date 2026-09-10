"""Main FLOW views expose split leaves only; parents stay in their workbench."""

from __future__ import annotations

from types import SimpleNamespace

from costflow.views.grid_columns import ViewMode
from costflow.views.shell.top_menu_bar import build_menus
from costflow.views.toolbar import TopToolbar


def _menu_action_ids(menu):
    ids = set()
    if not hasattr(menu, "actions"):
        return {str(menu.property("costflow_action_id") or "")}
    for action in menu.actions():
        action_id = str(action.property("costflow_action_id") or "")
        if action_id:
            ids.add(action_id)
        child = action.menu()
        if child is not None:
            ids.update(_menu_action_ids(child))
    return ids


def test_main_flow_gather_hides_split_parents_even_with_stale_false_flag(
    loaded_window, monkeypatch
):
    window = loaded_window
    window._v2_view_mode = ViewMode.FLOW
    window._v2_hide_split_rows = False
    window._costflow_split_engine = SimpleNamespace(
        rows_to_hide_when_split_hidden=lambda: ["split-parent"]
    )
    window._costflow_cost_codes = object()
    monkeypatch.setattr(window, "_v2_ensure_splits_for_records", lambda _records: None)
    monkeypatch.setattr(window, "_v2_compute_project_hide_ids", lambda _records: set())
    monkeypatch.setattr(window, "_v2_load_budgets", lambda: {})
    monkeypatch.setattr(window, "_v2_user_modified_cells", lambda: set())
    monkeypatch.setattr(window, "_v2_adjustment_logs", lambda: {})
    monkeypatch.setattr(window, "_v2_analysis_overrides", lambda: {})
    monkeypatch.setattr(window, "_v2_grid_cache_signature", lambda *_args: ("leaf-only",))
    monkeypatch.setattr(window, "_v2_grid_cache_hit", lambda *_args: False)

    context = window._v2_grid_gather_ctx([])

    assert context is not None
    assert context["hide_split_ids"] == {"split-parent"}


def test_split_show_action_is_absent_from_both_main_menus(qapp):
    toolbar = TopToolbar()
    parent = SimpleNamespace(
        _v2_on_toolbar_action=lambda *_args: None,
    )
    menu_parent = toolbar
    try:
        toolbar_keys = {key for _action, key in toolbar._i18n_actions}
        assert "tb.splits.show" not in toolbar_keys
        assert "tb.splits.open_parents" in toolbar_keys

        menu_ids = set()
        for _label, _icon, menu in build_menus(parent, menu_parent):
            menu_ids.update(_menu_action_ids(menu))
        assert "splits.show" not in menu_ids
        assert "panels.tools.open" in menu_ids
        assert "splits.open_parents" in _menu_action_ids(toolbar.btn_hide_splits.menu())
    finally:
        toolbar.deleteLater()
        qapp.processEvents()


def test_split_toolbar_cannot_publish_a_parents_shown_state(qapp):
    toolbar = TopToolbar()
    try:
        toolbar.set_split_rows_hidden(False)
        assert toolbar.btn_hide_splits.isChecked() is True
        assert "shown" not in toolbar.btn_hide_splits.toolTip().casefold()
    finally:
        toolbar.deleteLater()
        qapp.processEvents()
