"""Real grid commits for each shipped project profile mapping and summary pipe."""
import time
from decimal import Decimal

from PyQt6.QtCore import Qt

from business_api.runtime_snapshots import PROJECT_INFO_PROFILE_FIELDS
from costflow.services.cloud_runtime import CloudScope
from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import _wait_until


def assert_project_values(actual, expected):
    for field, value in expected.items():
        observed = actual[field]
        if field.endswith("_area") or field.endswith("_floor_count"):
            assert Decimal(str(observed).replace(",", "")) == Decimal(str(value)), (field, observed, value)
        elif field.endswith(("_show_in_cost_summary", "_is_sub_row")):
            assert str(observed).lower() in {"true", "false", "1", "0", "yes", "no"}, (field, observed)
            assert (str(observed).lower() in {"true", "1", "yes"}) == value, (field, observed, value)
        else:
            assert str(observed) == str(value), (field, observed, value)


def accept_project_fields(windows, runtimes, qapp, repository, run, record_property):
    window = windows[0]
    matrix = []

    def ready(mode):
        snapshot = window._v2_cloud_snapshot
        return (snapshot is not None and snapshot.scope.view_key == mode.value
                and window._v2_cloud_loading_scope is None
                and not window._v2_cloud_showing_last_known)

    def navigate(mode):
        window._v2_on_view_mode_changed(mode)
        assert _wait_until(qapp, lambda: ready(mode), timeout=45), (
            mode, window._v2_cloud_last_mutation_error, window._v2_cloud_page_unavailable_reason)

    def cell(field, project="project-1"):
        model = window._v2_dyn_grid.grid_model()
        metadata = window._v2_cloud_row_metadata
        row = next(row for row in model.rows() if any(
            str(descriptor.get("entity_id") or "").split(":", 1)[0] == project
            for descriptor in (metadata.get(row.row_id, {}).get("field_mutations") or {}).values()))
        columns = {column.key: i for i, column in enumerate(model.columns())}
        assert field in columns, (field, sorted(columns))
        position = columns[field]
        index = model.index(model.row_for_id(row.row_id), position)
        assert model.flags(index) & Qt.ItemFlag.ItemIsEditable, (field, row.editable_override)
        return model, index, metadata[row.row_id]["field_mutations"][field]

    def edit(field, value):
        model, index, descriptor = cell(field)
        if field == "project_info_area_type" or (field == "project_info_is_sub_row" and value == "yes"):
            from PyQt6.QtTest import QTest

            from costflow.views.grid import FilterDropdownEditor

            grid = window._v2_dyn_grid
            grid.openPersistentEditor(index)
            editor = grid.indexWidget(index)
            assert isinstance(editor, FilterDropdownEditor), field
            choices = editor._grid_choices
            label = next(label for label, choice in choices.items() if choice.semantic_value == value)
            item = next(editor._list.item(i) for i in range(editor._list.count()) if editor._list.item(i).text() == label)
            QTest.mouseClick(editor._list.viewport(), Qt.MouseButton.LeftButton,
                             pos=editor._list.visualItemRect(item).center())
            grid.closePersistentEditor(index)
            assert model.data(index, model.SEMANTIC_EDIT_ROLE) == value, {
                "field": field, "expected": value, "semantic": model.data(index, model.SEMANTIC_EDIT_ROLE),
                "display": model.data(index), "editor_value": editor.currentText(),
                "error": window._v2_cloud_last_mutation_error,
                "active_field": getattr((window._v2_cloud_active_mutation or {}).get("command"), "field_key", None),
                "queued_fields": [getattr(entry.get("command"), "field_key", None) for entry in window._v2_cloud_mutation_queue]}
        elif field in {"summary_area_type", "project_info_floor_count"}:
            from PyQt6.QtTest import QTest
            from PyQt6.QtWidgets import QLineEdit

            grid = window._v2_dyn_grid
            grid.openPersistentEditor(index)
            editor = grid.indexWidget(index)
            assert isinstance(editor, QLineEdit), field
            QTest.mouseClick(editor, Qt.MouseButton.LeftButton)
            editor.selectAll()
            QTest.keyClicks(editor, str(value))
            QTest.keyClick(editor, Qt.Key.Key_Return)
            # Enter must submit before a pending HTTP callback can repaint the cell.
            assert str(model.data(index, model.SEMANTIC_EDIT_ROLE)) == str(value), {
                "field": field, "observed": model.data(index, model.SEMANTIC_EDIT_ROLE),
                "expected": value, "error": window._v2_cloud_last_mutation_error}
            grid.closePersistentEditor(index)
        else:
            assert model.setData(index, value, Qt.ItemDataRole.EditRole), field
        for previous in matrix:
            if previous["view"] == window._v2_view_mode.value and previous["field"] == field:
                previous["status"] = "superseded_by_later_explicit_input"
        matrix.append({"view": window._v2_view_mode.value, "field": field,
                       "entity": descriptor["entity_type"], "server_field": descriptor["field_key"], "status": "submitted"})

    def drained():
        return (window._v2_cloud_active_mutation is None and not window._v2_cloud_mutation_queue
                and window._v2_undo_stack.worker is None and not window._v2_undo_stack.pending
                and not window._v2_cloud_last_mutation_error)

    def settle(mode):
        assert _wait_until(qapp, drained, timeout=45), (
            window._v2_cloud_last_mutation_error, len(window._v2_cloud_mutation_queue),
            bool(window._v2_undo_stack.pending))
        assert _wait_until(qapp, lambda: ready(mode), timeout=45), window._v2_cloud_page_unavailable_reason

    navigate(ViewMode.PROJECT_INFO)
    expected_profile = {}
    expected_info = {}
    visible_fields = {column.key for column in window._v2_dyn_grid.grid_model().columns()}
    assert {"project_info_latest_progress", "project_info_area_type", "project_info_floor_count"} <= visible_fields
    edit("project_info_latest_progress", "First stage")
    edit("project_info_latest_progress", "Second stage")
    for index, (field, canonical) in enumerate(PROJECT_INFO_PROFILE_FIELDS.items()):
        if field not in visible_fields:
            matrix.append({"view": "project_info", "field": field, "entity": "project_profile",
                           "server_field": canonical, "status": "no_column_in_current_grid"})
            continue
        if canonical == "area_type":
            value = "living_area"
        elif canonical == "show_in_cost_summary":
            value = False
        elif canonical == "floor_count":
            value = "3"
        elif canonical.endswith("_area"):
            value = str(Decimal("100.25") + index)
        else:
            value = "Synthetic " + canonical
        expected_profile[canonical] = value
        expected_info[field] = value
        edit(field, value)
    edit("custom_release249_text", "Synthetic project-info custom value")
    expected_info["custom_release249_text"] = "Synthetic project-info custom value"
    peer = windows[1]
    peer._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    assert _wait_until(qapp, lambda: peer._v2_cloud_snapshot is not None
        and peer._v2_cloud_snapshot.scope.view_key == "project_info"
        and peer._v2_cloud_loading_scope is None, timeout=30)
    peer_model = peer._v2_dyn_grid.grid_model()
    peer_row = next(row for row in peer_model.rows() if row.row_id == "project-2")
    peer_column = next(i for i, column in enumerate(peer_model.columns()) if column.key == "project_info_latest_progress")
    started = time.perf_counter()
    assert peer_model.setData(peer_model.index(peer_model.row_for_id(peer_row.row_id), peer_column), "Independent project progress")
    record_property("other_project_input_seconds", time.perf_counter() - started)
    assert time.perf_counter() - started < 1
    settle(ViewMode.PROJECT_INFO)

    async def check_profile():
        async with repository._pool.connection() as connection:
            profile = await (await connection.execute(
                "select * from cloud_project_profile where org_id='local' and project_id='project-1'")).fetchone()
            for field, value in expected_profile.items():
                actual = profile[field]
                if field == "show_in_cost_summary":
                    assert actual is not None and str(actual).lower() in {"true", "false", "1", "0"}, (field, actual)
                    assert (str(actual).lower() in {"true", "1"}) == value, (field, actual, value)
                elif field.endswith("_area") or field == "floor_count":
                    assert Decimal(str(actual)) == Decimal(str(value)), (field, actual, value)
                else:
                    assert str(actual) == value, (field, actual, value)
            other = await (await connection.execute("select latest_progress from cloud_project_profile "
                "where org_id='local' and project_id='project-2'")).fetchone()
            assert other and other["latest_progress"] == "Independent project progress"
            custom = await (await connection.execute("select value,revision from cloud_custom_cell_values "
                "where org_id='local' and view_key='project_info' and row_key='project-1' "
                "and column_key='custom_release249_text'")).fetchone()
            assert custom and custom["value"] == expected_info["custom_release249_text"] and custom["revision"] > 0
    assert _wait_until(qapp, lambda: peer._v2_cloud_active_mutation is None and not peer._v2_cloud_mutation_queue, timeout=30)
    run(check_profile())
    for row in matrix:
        if row["status"] == "submitted":
            row["status"] = "database_verified"
    edit("project_info_show_in_cost_summary", True)
    expected_info["project_info_show_in_cost_summary"] = True
    settle(ViewMode.PROJECT_INFO)
    edit("project_info_project_id", "CF249-ONE")
    edit("project_info_project_name", "Synthetic 249 Project One")
    expected_info.update(project_info_project_id="CF249-ONE", project_info_project_name="Synthetic 249 Project One")
    settle(ViewMode.PROJECT_INFO)
    edit("project_info_is_sub_row", "yes")
    settle(ViewMode.PROJECT_INFO)
    assert window._v2_cloud_row_payload("project-1")["project_info_is_sub_row"] is True
    edit("project_info_is_sub_row", "")
    settle(ViewMode.PROJECT_INFO)
    expected_info["project_info_is_sub_row"] = False

    navigate(ViewMode.COST_SUMMARY)
    summary = {"summary_project_type": "Synthetic summary type", "summary_cost_owner": "Synthetic summary owner",
               "summary_latest_progress": "Synthetic summary progress", "summary_area_type": "building_area",
               "summary_pending_cost_note": "Synthetic summary note", "custom_release249_text": "Synthetic summary custom value"}
    for field, value in summary.items():
        edit(field, value)
        if field.startswith("summary_") and field != "summary_pending_cost_note":
            expected_info[field.replace("summary_", "project_info_", 1)] = value
    settle(ViewMode.COST_SUMMARY)
    # Independent user/runtime must verify a fresh server envelope, not the
    # edited window's local display or a previously verified cache entry.
    independent = runtimes[1].revalidate_authoritative_snapshot(CloudScope("desktop-b", "local", "project-1", "cost_summary"))
    values = next(row["values"] for row in independent.payload["rows"] if row["row_key"] == "project-1")
    for field, expected in summary.items():
        assert values[field] == expected, (field, values[field], expected)
    # Exercise a standalone custom edit after all other rollups are visible.
    # A concurrent project profile job must not hide a missing publication.
    summary["custom_release249_text"] = "Independent custom edit"
    edit("custom_release249_text", summary["custom_release249_text"])
    settle(ViewMode.COST_SUMMARY)
    independent = runtimes[1].revalidate_authoritative_snapshot(CloudScope("desktop-b", "local", "project-1", "cost_summary"))
    values = next(row["values"] for row in independent.payload["rows"] if row["row_key"] == "project-1")
    for field, expected in summary.items():
        assert values[field] == expected, (field, values[field], expected)
    navigate(ViewMode.PROJECT_INFO)
    model, index, _descriptor = cell("project_info_latest_progress")
    assert model.data(index, model.SEMANTIC_EDIT_ROLE) == summary["summary_latest_progress"]
    model, index, _descriptor = cell("project_info_project_name")
    assert model.data(index, model.SEMANTIC_EDIT_ROLE) == "Synthetic 249 Project One"
    for row in matrix:
        if row["status"] in {"database_verified", "submitted"}:
            row["status"] = "grid_http_database_refresh_verified"
    record_property("project_field_write_matrix", matrix)
    record_property("project_field_boundary", "real grid and delegate commits; actual HTTP/PG; custom cells in both views; physical second PC unverified")
    return {"project_info": expected_info, "cost_summary": summary}
