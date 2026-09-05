from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from costflow.constants import SAVE_MODE_SUPPLIER
from costflow.services.download_selection import DOWNLOAD_CHECK_KEY, build_download_tasks
from costflow.services.right_click_actions import SelectionRow
from costflow.views.grid import Grid
from costflow.views.grid_columns import GridRow, ViewMode


def _grid_row(index):
    flow = index // 2 if index < 240 else index - 120
    return GridRow(
        row_id=f"leaf-{index}",
        record_id=flow,
        level=0,
        source_key="speed_lark",
        record_key=f"flow-{flow}",
        cells={"request_no": str(flow), "flow_url": f"https://example.test/flow/{flow}"},
        raw_cells={"row_kind": "detail"},
    )


def _selection(row, supplier="ABC"):
    return SelectionRow(
        row_id=row.row_id,
        record_id=row.record_id,
        record_key=row.record_key,
        source_key=row.source_key,
        request_no=row.cells["request_no"],
        flow_url=row.cells["flow_url"],
        attachment_count="1",
        values={"recognized_vendor_name": supplier},
    )


def test_download_checks_follow_filtered_details_not_viewport_or_sort(qapp, tmp_path):
    grid = Grid()
    grid.resize(850, 420)
    grid.set_view_mode(ViewMode.FLOW)
    all_rows = [_grid_row(index) for index in range(1300)]
    grid.set_rows(all_rows[:320])
    grid.set_download_scope(("project-1", "rev-1"), complete=True)
    grid.set_download_mode(True)
    grid.show()
    qapp.processEvents()
    try:
        assert len(grid.checked_download_rows()) == 320
        tasks, rejected = build_download_tasks(
            [_selection(row) for row in grid.checked_download_rows()],
            SAVE_MODE_SUPPLIER,
            str(tmp_path),
        )
        assert len(tasks) == 200
        assert rejected == []
        model = grid.grid_model()
        assert model.columns()[-1].key == DOWNLOAD_CHECK_KEY
        edited = []
        grid.cellEdited.connect(lambda *args: edited.append(args))
        index = model.index(0, model.columnCount() - 1)
        grid.setCurrentIndex(index)
        grid.scrollTo(index)
        QTest.keyClick(grid, Qt.Key.Key_Space)
        assert model.data(index, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Unchecked
        assert len(grid.checked_download_rows()) == 319
        assert edited == []
        grid.set_rows(list(reversed(all_rows[:320])))
        qapp.processEvents()
        assert "leaf-0" not in {row.row_id for row in grid.checked_download_rows()}
        grid.set_rows(all_rows[50:100])
        qapp.processEvents()
        assert {row.row_id for row in grid.checked_download_rows()} == {
            row.row_id for row in all_rows[50:100]
        }
        grid.setRowHidden(1, True)
        qapp.processEvents()
        assert len(grid.checked_download_rows()) == 49
        grid.invert_download_selection()
        assert grid.checked_download_rows() == []
        grid.set_download_scope(("project-1", "rev-2"), complete=True)
        qapp.processEvents()
        assert grid.checked_download_rows() == []
        assert model.download_selection.needs_reselection
        grid.select_all_download_rows(True)
        assert len(grid.checked_download_rows()) == 49
        assert DOWNLOAD_CHECK_KEY not in {column.key for column in grid.export_snapshot().columns}
        grid.set_download_mode(False)
        assert DOWNLOAD_CHECK_KEY not in {column.key for column in model.columns()}
    finally:
        grid.close()
        grid.deleteLater()
        qapp.processEvents()


def test_supplier_targets_accumulate_before_link_deduplication(tmp_path):
    row_a, row_b = _grid_row(0), _grid_row(1)
    tasks, rejected = build_download_tasks(
        [_selection(row_a, "ABC"), _selection(row_b, "DEF"), _selection(row_b, "DEF")],
        SAVE_MODE_SUPPLIER,
        str(tmp_path),
    )
    assert not rejected
    assert len(tasks) == 1
    assert {Path(target).parent.name for target in tasks[0]["target_dirs"]} == {"ABC", "DEF"}
    assert len(tasks[0]["target_dirs"]) == 2


def test_separate_ramp_receipts_same_day_never_share_the_skip_folder(tmp_path):
    first = replace(_selection(_grid_row(0), "CON"), source_key="ramp", request_no="20260831")
    second = replace(first, row_id="second-payment", flow_url="https://example.test/another-receipt")
    tasks, _ = build_download_tasks([first, second], SAVE_MODE_SUPPLIER, str(tmp_path))
    assert len(tasks) == 2
    assert tasks[0]["target_dirs"] != tasks[1]["target_dirs"]
    assert all(Path(task["target_dirs"][0]).parent.name == "_CON" for task in tasks)


def test_archive_retry_copies_local_files_without_browser_and_preserves_collision(
    qapp, tmp_path, monkeypatch
):
    import costflow.integrations.download as integration
    from costflow.integrations.download_archive import copy_download_targets

    tasks, _ = build_download_tasks(
        [_selection(_grid_row(0), "ABC"), _selection(_grid_row(1), "DEF")],
        SAVE_MODE_SUPPLIER,
        str(tmp_path),
    )
    task = tasks[0]
    source, destination = map(Path, task["target_dirs"])
    source.mkdir(parents=True)
    destination.mkdir(parents=True)
    (source / "invoice.pdf").write_bytes(b"verified invoice")
    (destination / "invoice.pdf").write_bytes(b"unrelated user file")
    assert copy_download_targets(task, str(tmp_path)) == [str(destination)]
    assert (destination / "invoice.pdf").read_bytes() == b"unrelated user file"
    # The user removes a conflicting file; retry must never revisit the website.
    (destination / "invoice.pdf").unlink()
    task["_download_complete"] = True
    monkeypatch.setattr(
        integration,
        "sync_playwright",
        lambda: (_ for _ in ()).throw(AssertionError("network retry")),
    )
    monkeypatch.setattr(integration, "chrome_profile_dir", lambda: str(tmp_path / "profile"))
    worker = integration.DownloadWorker(tasks, str(tmp_path))
    worker.run()
    assert worker.completed_tasks == 1
    assert worker.failed_tasks == 0
    assert task["_copy_failures"] == []
    assert (destination / "invoice.pdf").read_bytes() == b"verified invoice"


def test_download_menu_is_after_ai_and_enters_checkbox_mode(qapp):
    from PyQt6.QtWidgets import QWidget

    from costflow.views.shell.top_menu_bar import build_menus

    class Window(QWidget):
        def _v2_on_toolbar_action(self, *_args):
            pass

        def _v2_enter_download_mode(self):
            self.entered = True

    window = Window()
    try:
        menus = build_menus(window, window)
        assert [icon for _, icon, _ in menus][-2:] == ["ai", "download"]
        menus[-1][2].aboutToShow.emit()
        assert window.entered
    finally:
        window.deleteLater()
