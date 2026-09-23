"""Explicit history navigation without changing filters or replaying an edit."""

from time import monotonic

from PyQt6.QtCore import QObject, QTimer

from costflow.services.i18n import t


def matching_cell(rows, location):
    """Match stable authority metadata, not translated labels or row positions."""
    kind, identity = location["entity_type"], location["entity_id"]
    field = location.get("field_key", "")
    for row in rows:
        values = row.get("values") or {}
        direct = row.get("entity_type") == kind and str(row.get("entity_id")) == identity
        record = location.get("record_id") and str(row.get("record_id")) == location["record_id"]
        split = location.get("row_id") and str(row.get("row_id") or row.get("row_key")) == location["row_id"]
        code = (location.get("cost_code") and str(values.get("scope_cost_code")) == location["cost_code"]
                and (not location.get("project_id") or str(values.get("project_id")) == location["project_id"]))
        descriptors = row.get("field_mutations") or {}
        for column, descriptor in descriptors.items():
            if descriptor.get("entity_type") == kind and str(descriptor.get("entity_id")) == identity:
                if not field or descriptor.get("field_key") == field or column == field:
                    return str(row["row_key"]), column
        parent = (location.get("off_process_cost_id") and
                  str(values.get("off_process_cost_id")) == location["off_process_cost_id"])
        custom = location.get("row_key") and str(row.get("row_key")) == location["row_key"]
        if direct or record or split or code or parent or custom:
            return str(row["row_key"]), ("" if parent else location.get("column_key") or field)
    return None


class EditHistoryLocator(QObject):
    def __init__(self, history):
        super().__init__(history)
        self.history = history
        self.target = None
        self.on_located = None
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.try_locate)

    def cancel(self):
        self.timer.stop()
        self.target = None
        self.on_located = None

    def locate(self, action, *, on_located=None):
        from costflow.services.scoped_views import Scope
        from costflow.views.grid_columns import ViewMode

        self.cancel()
        history, window = self.history, self.history.window
        location = action.get("location")
        if not location or history.identity != history._scope():
            history._hint(t("undo_history.location_unavailable"))
            return
        try:
            mode = ViewMode(location["view_key"])
        except (ValueError, KeyError):
            history._hint(t("undo_history.location_unavailable"))
            return
        projects = tuple(action.get("project_ids") or ())
        project = location.get("project_id") or (projects[0] if len(projects) == 1 else "__org__")
        current_mode = window.__dict__.get("_v2_view_mode")
        if project != window.__dict__.get("_v2_cloud_project_id") or mode != current_mode:
            if project == "__org__":
                window._nav_apply(None, mode.value)
            else:
                window._nav_apply_scoped(Scope("project_id", project), mode.value)
        self.target = (dict(location), history.identity, project, mode, monotonic() + 15)
        self.on_located = on_located
        history._hint(t("undo_history.locating"))
        self.timer.start()
        self.try_locate()

    def try_locate(self):
        if self.target is None:
            return
        location, identity, project, mode, deadline = self.target
        history, window = self.history, self.history.window
        if identity != history._scope() or window.__dict__.get("_v2_cloud_session_loss_applied"):
            self.cancel()
            return
        if (window.__dict__.get("_v2_cloud_project_id") != project
                or window.__dict__.get("_v2_view_mode") != mode):
            self.cancel()
            history._hint(t("undo_history.location_unavailable"))
            return
        snapshot = window.__dict__.get("_v2_cloud_snapshot")
        if snapshot is not None and snapshot.scope.project_id == project and snapshot.scope.view_key == mode.value:
            if snapshot.state in {"ready", "verified_empty"}:
                # Only report success against the actual published, visible UI.
                # Inactive grids retain rows while composite widgets are shown.
                callback = self.on_located
                self.cancel()
                located = self._select(window, snapshot, location, project, mode)
                if located:
                    history._hint(t("undo_history.located"))
                    if callback is not None:
                        callback()
                    return
                if not snapshot.has_more:
                    history._hint(t("undo_history.location_unavailable"))
                    return
                self.target = (location, identity, project, mode, deadline)
                self.on_located = callback
                self.timer.start()
        if monotonic() >= deadline:
            self.cancel()
            history._hint(t("undo_history.location_unavailable"))

    @staticmethod
    def _select(window, snapshot, location, project, mode):
        if mode.value == "project_budget":
            widget = window.__dict__.get("_v2_budget_workbook")
            return bool(widget is not None and widget.isVisible() and
                        widget.locate_authoritative_version("" if project == "__org__" else project, location.get("version_id", "")))
        if mode.value == "metrics":
            widget = window.__dict__.get("_v2_metrics_widget")
            if widget is None or not widget.isVisible():
                return False
            for (kind, row_id, field), descriptor in (window.__dict__.get("_v2_cloud_metrics_mutations") or {}).items():
                if (descriptor.get("entity_type") == location["entity_type"]
                        and str(descriptor.get("entity_id")) == location["entity_id"]
                        and (not location.get("field_key") or descriptor.get("field_key") == location["field_key"])):
                    return widget.locate_authoritative_cell(kind, row_id, field)
            return False
        grid = window.__dict__.get("_v2_dyn_grid")
        if location["entity_type"] == "custom_column":
            if grid is None or not grid.isVisible():
                return False
            model = grid.grid_model()
            column = next((i for i, candidate in enumerate(model.columns())
                           if candidate.key == location.get("column_key")), None)
            if column is None or grid.isColumnHidden(column):
                return False
            row = next((i for i in range(model.rowCount()) if not grid.isRowHidden(i)), None)
            if row is not None:
                grid.setCurrentIndex(model.index(row, column))
                grid.scrollTo(model.index(row, column))
            else:
                grid.horizontalScrollBar().setValue(grid.horizontalHeader().sectionPosition(column))
            grid.horizontalHeader().setFocus()
            return True
        cell = matching_cell(snapshot.rows, location)
        if grid is None or cell is None or not grid.isVisible():
            return False
        model = grid.grid_model()
        row = model.row_for_id(cell[0])
        columns = model.columns()
        column = next((i for i, candidate in enumerate(columns) if candidate.key == cell[1]), None)
        if column is None and not cell[1]:
            column = next((i for i in range(len(columns)) if not grid.isColumnHidden(i)), None)
        if row is None or column is None or grid.isRowHidden(row) or grid.isColumnHidden(column):
            return False
        window._v2_jump_to_cell(cell[0], columns[column].key)
        if location["entity_type"] == "off_process_payment":
            return window._v2_show_off_process_payment_details(grid, cell[0], payment_id=location["entity_id"])
        return True
