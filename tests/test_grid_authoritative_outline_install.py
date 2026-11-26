"""Authoritative publication applies one final outline, not two full-table passes."""

import time
from collections import Counter

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QTableView

from costflow.services.ui_responsiveness import UiEventLoopGapProbe
from costflow.views import grid as grid_module
from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode


def _rows():
    return [GridRow(row_id=str(index), record_id=index, level=0, cost_code_level=level)
            for index, level in enumerate((1, 2, 3, 1, 2, 3))]


@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize("row_level", [1, 2, 4])
def test_authoritative_outline_applies_each_row_once(qapp, monkeypatch, mirror, row_level):
    monkeypatch.setattr(grid_module, "_FROZEN_VIEW_MIRROR_OFF", not mirror)
    grid = Grid()
    grid._levels_by_mode = {ViewMode.FLOW.value: (row_level, 4)}
    calls = []
    original = grid.setRowHidden

    def observe(row, hidden):
        calls.append((row, hidden))
        return original(row, hidden)

    monkeypatch.setattr(grid, "setRowHidden", observe)
    rows = _rows()
    try:
        grid.apply_authoritative_rows(rows=rows, mode=ViewMode.FLOW, frozen_count=2)
        affected = range(len(rows)) if mirror else [i for i, row in enumerate(rows) if row.cost_code_level > row_level]
        assert Counter(row for row, _hidden in calls) == Counter(affected)
        for index, row in enumerate(rows):
            expected = row.cost_code_level > row_level
            assert grid.isRowHidden(index) == expected
            if mirror:
                assert grid._frozen_view.isRowHidden(index) == expected
        assert grid._frozen_count == 2
    finally:
        grid.deleteLater()


def test_row_visibility_noop_never_reenters_qt(qapp, monkeypatch):
    grid = Grid()
    calls = []
    original = QTableView.setRowHidden

    def observe(view, row, hidden):
        if view is grid:
            calls.append((row, hidden))
        return original(view, row, hidden)

    try:
        grid.apply_authoritative_rows(rows=_rows(), mode=ViewMode.FLOW)
        monkeypatch.setattr(QTableView, "setRowHidden", observe)
        grid.setRowHidden(1, False)
        grid.setRowHidden(1, True)
        grid.setRowHidden(1, True)
        grid.setRowHidden(1, False)
        assert calls == [(1, True), (1, False)]
        assert not grid.isRowHidden(1)
    finally:
        grid.deleteLater()


@pytest.mark.parametrize("mirror", [False, True])
def test_manual_nested_outline_survives_authoritative_replacement(qapp, monkeypatch, mirror):
    monkeypatch.setattr(grid_module, "_FROZEN_VIEW_MIRROR_OFF", not mirror)
    grid = Grid()
    monkeypatch.setattr(grid, "_persist_cc_levels", lambda: None)
    try:
        grid.apply_authoritative_rows(rows=_rows(), mode=ViewMode.FLOW, frozen_count=2)
        grid._on_outline_toggle(1)
        grid._on_outline_toggle(0)
        grid.apply_authoritative_rows(rows=_rows(), mode=ViewMode.FLOW, frozen_count=2)
        assert grid._model._collapsed == {0, 1}
        assert [grid.isRowHidden(i) for i in range(6)] == [False, True, True, False, False, False]
        grid._on_outline_toggle(0)
        assert [grid.isRowHidden(i) for i in range(6)] == [False, False, True, False, False, False]
        if mirror:
            assert [grid._frozen_view.isRowHidden(i) for i in range(6)] == [False, False, True, False, False, False]
    finally:
        grid.deleteLater()


@pytest.mark.performance_experiment
def test_fifty_thousand_grouped_rows_install_without_one_second_gui_gap(qapp, record_property):
    grid = Grid()
    grid.resize(1200, 800)
    grid._levels_by_mode = {ViewMode.FLOW.value: (4, 4)}
    rows = [GridRow(row_id=str(index), record_id=index, level=0,
                    cost_code_level=1 if index % 400 == 0 else 2,
                    is_group=index % 400 == 0, cells={"flow_detail": str(index)})
            for index in range(50000)]
    gap = UiEventLoopGapProbe()
    timer = QTimer(grid)
    timer.setInterval(20)
    timer.timeout.connect(gap.record)
    try:
        grid.show()
        qapp.processEvents()
        started = time.perf_counter()
        gap.record()
        timer.start()
        grid.apply_authoritative_rows(rows=rows, mode=ViewMode.FLOW, frozen_count=2)
        grid.viewport().repaint()
        qapp.processEvents()
        gap.record()
        record_property("installed_and_painted_ms", (time.perf_counter() - started) * 1000)
        record_property("maximum_ui_gap_ms", gap.snapshot().maximum_ms)
        assert grid.grid_model().rowCount() == 50000
        assert not grid.isRowHidden(49999)
        assert gap.snapshot().maximum_ms < 1000
    finally:
        timer.stop()
        grid.close()
        grid.deleteLater()


def test_grouped_flow_wheel_on_fractional_screen_retains_whole_device_pixels(qapp, monkeypatch):
    from PyQt6.QtCore import QPoint, QPointF, Qt
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtWidgets import QApplication

    grid = Grid()
    rows = [GridRow(row_id=str(i), record_id=i, level=0) for i in range(120)]
    grid.resize(640, 320)
    grid.apply_authoritative_rows(rows=rows, mode=ViewMode.FLOW, frozen_count=2)
    grid.show()
    qapp.processEvents()
    port = grid.viewport()
    bar = grid.verticalScrollBar()
    bar.setSingleStep(23)
    point = QPointF(port.rect().center())

    def wheel(delta):
        event = QWheelEvent(point, point, QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.ScrollUpdate, False)
        QApplication.sendEvent(port, event)
        qapp.processEvents()
        return bar.value()

    try:
        monkeypatch.setattr(port, "devicePixelRatioF", lambda: 1.25)
        bar.setValue(0)
        after = wheel(-120)
        assert after > 0 and (1.25 * after).is_integer()
        assert wheel(120) == 0
        bar.setValue(bar.maximum() - 1)
        assert wheel(-120) == bar.maximum()
        assert bar.singleStep() == 23
    finally:
        grid.close()
        grid.deleteLater()
