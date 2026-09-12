from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from costflow.constants import SAVE_MODE_SUPPLIER
from costflow.services.download_selection import DOWNLOAD_CHECK_KEY, build_download_tasks
from costflow.services.right_click_actions import SelectionRow
from costflow.views.grid import Grid
from costflow.views.grid_columns import GridRow, ViewMode


def test_partial_download_scope_requires_explicit_checks():
    from costflow.services.download_selection import DownloadSelection

    selection = DownloadSelection(enabled=True)
    selection.rebind(["first", "second"], "partial", complete=False)
    assert selection.checked == set()
    selection.toggle("second", True)
    assert selection.checked == selection.explicit_checked == {"second"}
    selection.rebind(["second", "first"], "partial", complete=False)
    assert selection.checked == {"second"}
    selection.rebind(["first", "second", "third"], "complete", complete=True)
    assert selection.needs_reselection
    assert not selection.checked


def test_same_version_preload_preserves_explicit_selection_without_defaulting_new_rows():
    from costflow.services.download_selection import DownloadSelection

    selection = DownloadSelection(enabled=True)
    selection.rebind(["a"], "page1", authority_binding="rev1", query_binding="q", complete=False)
    selection.toggle("a", True)
    selection.rebind(["a", "b"], "page2", authority_binding="rev1", query_binding="q", complete=False)
    assert selection.checked == selection.explicit_checked == {"a"}
    assert not selection.needs_reselection
    selection.rebind(["a", "b", "c"], "page3", authority_binding="rev1", query_binding="q", complete=True)
    assert selection.checked == {"a"}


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


def test_checked_entry_retains_recognized_supplier_for_destination(qapp, tmp_path):
    from costflow.app.controllers.download_controller import DownloadMixin

    grid = Grid()
    grid.set_view_mode(ViewMode.FLOW)
    row = _grid_row(1)
    row.raw_cells.update(payee="Original Payee", recognized_vendor_name="Home Depot")
    grid.set_rows([row])
    grid.set_download_scope(("project", "revision"), complete=True)
    grid.set_download_mode(True)
    owner = SimpleNamespace(_v2_cloud_authority_active=lambda: False)
    owner._v2_download_context_error = lambda context, **kw: DownloadMixin._v2_download_context_error(
        owner, context, **kw)
    try:
        context, reason = DownloadMixin._v2_checked_download_context(owner, grid)
        assert not reason
        tasks, rejected = build_download_tasks(context.rows, SAVE_MODE_SUPPLIER, str(tmp_path))
        assert not rejected
        assert tasks[0]["supplier_folder"] == "Home Depot"
        assert tasks[0]["payee"] == "Home Depot"
        assert Path(tasks[0]["target_dirs"][0]).parent.name == "Home Depot"
    finally:
        grid.close()
        grid.deleteLater()
        qapp.processEvents()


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


def _query_snapshot(rows, *, search="", sorts=(), revision="rev-1", **scope_changes):
    from costflow.app.controllers.cloud_authority import (
        _canonical_flow_query_request,
        _flow_query_hash,
        _flow_query_request_cursor,
    )

    scope = dict(account_id="alice", org_id="org", project_id="project-1", view_key="flow", project_ids=())
    scope.update(scope_changes)
    query = _canonical_flow_query_request({"search": search, "sorts": sorts})
    return SimpleNamespace(
        scope=SimpleNamespace(**scope), rows=tuple(rows), revision=revision,
        query_hash=_flow_query_hash(query), page_cursor=_flow_query_request_cursor(query),
    )


def test_server_query_refilter_reselects_but_sort_and_paging_keep_scope_guards(qapp):
    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    grid = Grid()
    grid.set_view_mode(ViewMode.FLOW)
    rows = [_grid_row(index) for index in range(6)]

    def publish(current, **query):
        snapshot = _query_snapshot(current, **query)
        CloudAuthorityMixin._v2_bind_download_scope(SimpleNamespace(), grid, snapshot, complete=True)
        grid.set_rows(current)
        qapp.processEvents()

    try:
        publish(rows[:4], search="first")
        grid.set_download_mode(True)
        selection = grid.grid_model().download_selection
        selection.toggle(rows[0].row_id, False)
        publish(rows[:4], search="second")
        assert selection.checked == {row.row_id for row in rows[:4]}
        assert not selection.needs_reselection
        publish(rows[1:3], search="third")
        assert selection.checked == {row.row_id for row in rows[1:3]}
        selection.toggle(rows[1].row_id, False)
        previous_binding = selection.binding
        publish(list(reversed(rows[1:3])), search="third", sorts=(("request_no", "desc"),))
        assert selection.binding != previous_binding
        assert selection.checked == {rows[2].row_id}
        assert not selection.needs_reselection
        publish(rows[1:5], search="third", sorts=(("request_no", "desc"),))
        assert selection.checked == set()
        assert selection.needs_reselection
        publish(rows[2:4], search="fourth")
        assert selection.checked == {row.row_id for row in rows[2:4]}
        assert not selection.needs_reselection
    finally:
        grid.close()
        grid.deleteLater()
        qapp.processEvents()


def test_server_query_download_scope_validates_continuation_filter_identity():
    import base64
    import json

    from costflow.app.controllers.cloud_authority import _flow_download_filter_key

    snapshot = _query_snapshot([], search="supplier")
    first_key = _flow_download_filter_key(snapshot)
    query = json.loads(base64.urlsafe_b64decode(snapshot.page_cursor[4:] + "=" * (-len(snapshot.page_cursor[4:]) % 4)))
    encoded = base64.urlsafe_b64encode(json.dumps([1, "scope", query, 200]).encode()).decode().rstrip("=")
    snapshot.page_cursor = "fq2." + encoded
    assert _flow_download_filter_key(snapshot) == first_key
    snapshot.query_hash = "unrelated-query"
    with pytest.raises(ValueError, match="query identity"):
        _flow_download_filter_key(snapshot)


@pytest.mark.parametrize("change", [
    {"account_id": "bob"}, {"org_id": "other"}, {"project_id": "project-2"},
    {"view_key": "cost_code"}, {"project_ids": ("project-2",)}, {"revision": "rev-2"},
])
def test_server_refilter_never_reselects_across_authority_change(qapp, change):
    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    grid = Grid()
    grid.set_view_mode(ViewMode.FLOW)
    rows = [_grid_row(0), _grid_row(1)]
    try:
        CloudAuthorityMixin._v2_bind_download_scope(SimpleNamespace(), grid, _query_snapshot(rows, search="first"), complete=True)
        grid.set_rows(rows)
        grid.set_download_mode(True)
        CloudAuthorityMixin._v2_bind_download_scope(SimpleNamespace(), grid, _query_snapshot(rows, search="second", **change), complete=True)
        qapp.processEvents()
        assert grid.checked_download_rows() == []
        assert grid.grid_model().download_selection.needs_reselection
    finally:
        grid.close()
        grid.deleteLater()
        qapp.processEvents()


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

        def _v2_open_download_panel(self):
            self.entered = True

    window = Window()
    try:
        menus = build_menus(window, window)
        assert [icon for _, icon, _ in menus][-2:] == ["ai", "download"]
        menus[-1][2].trigger()
        assert window.entered
    finally:
        window.deleteLater()


@pytest.mark.parametrize("mode", [ViewMode.FLOW, ViewMode.COST_CODE])
def test_local_header_filter_callback_reselects_same_results_but_not_sort_or_repaint(
    loaded_window, qapp, monkeypatch, mode
):
    from costflow.views.excel_header_menu import HeaderFilterSpec
    from tests.test_cloud_view_authority import _envelope, _Runtime, _Scope, _wait_until

    window = loaded_window
    scope = _Scope("acct", "org", "project", mode.value)
    runtime = _Runtime({mode.value: _envelope(scope)})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = mode
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    rows = [_grid_row(index) for index in range(3)]
    for row, detail in zip(rows, ("Alpha", "Alpine", "Beta"), strict=True):
        row.cells["flow_detail"] = detail
        row.raw_cells["flow_detail"] = detail
    window._v2_base_grid_rows = rows
    window._v2_cloud_flow_base_rows = rows
    window._v2_cloud_flow_base_total_count = len(rows)
    window._v2_cloud_flow_base_next_cursor = ""
    window._v2_cloud_flow_base_verified_complete = True
    monkeypatch.setattr(window, "_v2_cloud_financial_binding", lambda *_args, **_kwargs: (SimpleNamespace(), None))
    monkeypatch.setattr(window, "_v2_publish_cloud_financial_surfaces", lambda _display: None)
    monkeypatch.setattr(window, "_v2_persist_active_filters", lambda: None)

    def apply_filter(text):
        window._v2_grid_header_filters = {"flow_detail": HeaderFilterSpec(
            column_key="flow_detail", text_mode="contains", text_query=text)}
        window._v2_owner_on_header_changed(window)
        qapp.processEvents()

    apply_filter("Al")
    grid = window._v2_dyn_grid
    grid.set_download_mode(True)
    first = grid.checked_download_rows()
    assert len(first) == 2
    omitted = first[0].row_id
    selection = grid.grid_model().download_selection
    selection.toggle(omitted, False)
    apply_filter("Alp")
    assert len(grid.checked_download_rows()) == 2
    assert not selection.needs_reselection
    selection.toggle(omitted, False)
    window._v2_grid_header_sorts = {"flow_detail": "desc"}
    window._v2_owner_on_header_changed(window)
    qapp.processEvents()
    assert {row.row_id for row in grid.checked_download_rows()} == {first[1].row_id}
    window._v2_apply_header_filters()
    qapp.processEvents()
    assert {row.row_id for row in grid.checked_download_rows()} == {first[1].row_id}
    selection.checked.clear()
    selection.needs_reselection = True
    apply_filter("Alpi")
    assert len(grid.checked_download_rows()) == 1
    assert not selection.needs_reselection

    # The real combination Apply button also owns its filter identity. Typing
    # a draft and repainting must leave the previous choices intact.
    from costflow.views.combo_filter import ComboCondition

    window._v2_grid_header_filters = {}
    monkeypatch.setattr(window, "_v2_project_filter", None)
    window.cmb_source_filter.set_checked_data(set())
    window.cmb_status_filter.set_checked_data(set())
    panel = window._v2_combo_panel
    for condition_row in panel._rows:
        condition_row.restore(ComboCondition())
    panel._rows[0].restore(ComboCondition(keys=["flow_detail"], terms=["Al"]))
    panel.btn_apply.click()
    assert _wait_until(qapp, lambda: len(grid.checked_download_rows()) == 2)
    previous = grid.checked_download_rows()
    selection.toggle(previous[0].row_id, False)
    panel._rows[0].terms_edit.setText("Alp")
    window._v2_bind_download_scope(grid, window._v2_cloud_snapshot, complete=True)
    qapp.processEvents()
    assert len(grid.checked_download_rows()) == 1
    panel.btn_apply.click()
    assert _wait_until(qapp, lambda: len(grid.checked_download_rows()) == 2)
    selection.toggle(previous[0].row_id, False)
    window._v2_apply_cloud_filters_locally()
    qapp.processEvents()
    assert len(grid.checked_download_rows()) == 1
    assert _wait_until(qapp, lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers))
