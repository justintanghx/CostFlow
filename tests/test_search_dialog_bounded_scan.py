import time
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QWidget

from costflow.views.app_widgets import SearchDialog
from costflow.views.grid import Grid
from costflow.views.grid_columns import GridColumn, GridRow


@pytest.fixture
def search_surface(qapp):
    parent = QWidget()
    grid = Grid(parent=parent)
    grid.set_matrix_columns([GridColumn("probe", "Probe", "test")])
    rows = [GridRow(str(n), n, 0, cells={"probe": "ordinary"}) for n in range(3000)]
    rows[-1].cells["probe"] = "末行 NEED-LE"
    grid.set_rows(rows)
    dialog = SearchDialog(parent, target_grid=grid)
    yield dialog, grid, rows
    dialog.close()
    parent.close()


def _finish(qapp, dialog):
    deadline = time.monotonic() + 5
    while dialog._local_search is not None and time.monotonic() < deadline:
        qapp.processEvents()
        QTest.qWait(2)
    assert dialog._local_search is None


def test_large_result_list_scrolls_and_selects_last_identity(qapp):
    from PyQt6.QtCore import Qt

    from costflow.views.search_result_list import SearchResultList

    view = SearchResultList()
    view.resize(360, 200)
    view.show()
    try:
        labels = []
        selected = []
        view.clicked.connect(lambda i: selected.append(i.data(Qt.ItemDataRole.UserRole)))

        def format_label(i):
            labels.append(i)
            return str(i)

        view.set_matches(range(30_000), format_label)
        last = view.results.index(29_999)
        view.scrollTo(last)
        qapp.processEvents()
        rect = view.visualRect(last)
        assert view.viewport().rect().intersects(rect)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        assert selected == [29_999] and view.item(29_999).text() == "29999"
        assert len(set(labels)) < 100
    finally:
        view.close()


def test_large_search_yields_and_reaches_last_row(qapp, search_surface):
    dialog, grid, rows = search_surface
    dialog.txt_query.setText("needle")
    dialog.search_all()
    assert getattr(dialog, "_local_search", None) is not None
    assert dialog.matches == []
    assert not dialog.lst_results.isEnabled()
    _finish(qapp, dialog)
    assert dialog.matches == [("v2", "2999", "probe")]
    assert dialog.lst_results.isEnabled()
    assert dialog._matches_context == dialog._current_result_context()


@pytest.mark.parametrize("change", ["data", "reset", "query", "close"])
def test_obsolete_partial_search_cannot_publish(qapp, search_surface, change):
    dialog, grid, rows = search_surface
    dialog.txt_query.setText("needle")
    dialog.search_all()
    assert getattr(dialog, "_local_search", None) is not None
    if change == "data":
        grid.grid_model().patch_cells({"2999": {"probe": "changed"}})
    elif change == "reset":
        grid.set_rows(rows[:10])
    elif change == "query":
        dialog.txt_query.setText("new query")
    else:
        dialog.reject()
    qapp.processEvents()
    assert dialog._local_search is None
    assert dialog.matches == []
    assert dialog._matches_context is None
    assert dialog.lst_results.isEnabled()


def test_completed_large_miss_is_not_published_before_scan(qapp, search_surface):
    dialog, grid, rows = search_surface
    dialog.txt_query.setText("never-present")
    dialog.search_all()
    assert getattr(dialog, "_local_search", None) is not None
    assert dialog._matches_context is None
    _finish(qapp, dialog)
    assert dialog.matches == []
    assert dialog._matches_context == dialog._current_result_context()
    assert dialog.lst_results.count() == 1


def test_same_authority_renewal_does_not_cancel_search(qapp, search_surface):
    dialog, grid, rows = search_surface
    dialog.parent_window._v2_cloud_snapshot = SimpleNamespace()
    dialog.txt_query.setText("needle")
    dialog.search_all()
    dialog.parent_window._v2_cloud_snapshot = SimpleNamespace()
    _finish(qapp, dialog)
    assert dialog.matches == [("v2", "2999", "probe")]


def test_new_query_owns_results_and_pending_replace_does_nothing(qapp, search_surface, monkeypatch):
    dialog, grid, rows = search_surface
    writes = []
    monkeypatch.setattr(dialog, "_replace_grid_matches", lambda *args: writes.append(args))
    dialog.txt_query.setText("needle")
    dialog.search_all()
    dialog.replace_all()
    dialog.replace_current()
    assert not writes
    dialog.txt_query.setText("missing")
    dialog.search_all()
    _finish(qapp, dialog)
    assert not dialog.matches
    assert dialog._matches_context == dialog._current_result_context()


def test_slow_display_scan_keeps_event_loop_running(qapp, search_surface, monkeypatch):
    from costflow.services.ui_responsiveness import UiEventLoopGapProbe
    from costflow.views import app_widgets

    dialog, grid, rows = search_surface
    original = app_widgets.normalize_for_search

    def slow_display(value):
        if value == "ordinary":
            time.sleep(0.0002)
        return original(value)

    monkeypatch.setattr(app_widgets, "normalize_for_search", slow_display)
    gap = UiEventLoopGapProbe()
    timer = QTimer(dialog)
    timer.setInterval(10)
    timer.timeout.connect(gap.record)
    gap.record()
    timer.start()
    dialog.txt_query.setText("needle")
    dialog.search_all()
    _finish(qapp, dialog)
    gap.record()
    timer.stop()
    assert gap.snapshot().sample_count > 5
    assert gap.snapshot().maximum_ms < 150
    assert dialog.matches == [("v2", "2999", "probe")]


def test_replacement_readback_message_waits_for_complete_rescan(qapp, search_surface):
    from costflow.services.i18n import t

    dialog, grid, rows = search_surface
    owner = dialog.parent_window
    owner._v2_dyn_grid = grid
    owner._v2_cloud_snapshot = SimpleNamespace(scope=None)
    dialog._authority_owner = owner
    dialog._replacement_snapshot = SimpleNamespace(scope=None)
    dialog._replacement_values = [("2999", "probe", "old", rows[-1].cells["probe"])]
    dialog._replacement_pending = True
    dialog._replacement_committed = True
    dialog.txt_query.setText("needle")
    dialog._refresh_replacement_results()
    assert dialog._local_search is not None
    assert dialog.status_label.text() != t("search.replace.results_refreshed")
    _finish(qapp, dialog)
    assert dialog.matches == [("v2", "2999", "probe")]
    assert dialog.status_label.text() == t("search.replace.results_refreshed")


def test_replace_after_completed_miss_cannot_dispatch_during_rescan(qapp, search_surface, monkeypatch):
    dialog, grid, rows = search_surface
    writes = []
    monkeypatch.setattr(dialog, "_replace_grid_matches", lambda *args: writes.append(args))
    dialog.txt_query.setText("needle")
    dialog._matches_context = dialog._current_result_context()
    dialog.matches = []
    dialog.replace_all()
    assert dialog._local_search is not None
    assert not writes
    _finish(qapp, dialog)
    assert not writes
