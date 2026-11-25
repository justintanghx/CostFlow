"""Non-modal scoped workbench for cost-owner, project-type and project windows."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QToolButton,
    QVBoxLayout,
)

from costflow import ui_colors
from costflow.cost_code import CostCodeIndex
from costflow.cost_code_display import format_cost_code_display
from costflow.db import Database
from costflow.services.analysis_views import UnifiedAnalysisPresenter
from costflow.services.i18n import add_listener, remove_listener, t
from costflow.services.project_views import CostSummaryFilter
from costflow.services.scoped_views import Scope, ScopedViewService, scoped_column_view_key
from costflow.views.grid import Grid, GridRow
from costflow.views.grid_columns import ViewMode, column_title, visible_columns
from costflow.views.presenter import build_cost_summary_rows, build_project_info_rows

VIEW_BUTTONS = (
    (ViewMode.COST_SUMMARY, "view.cost_summary"),
    (ViewMode.PROJECT_INFO, "view.project_info"),
    (ViewMode.FLOW, "view.flow"),
    (ViewMode.COST_CODE, "view.cost_code"),
    (ViewMode.SUPPLIER, "view.supplier"),
    (ViewMode.METRICS, "view.metrics"),
    (ViewMode.FEE_CATEGORY, "view.fee_category"),
)

MODULE_BUTTONS = (
    ("modules.contract_ledger", "view.contract_ledger"),
    ("modules.labor_analysis", "dlg.scoped.module.labor_analysis"),
    ("modules.supplier_maintenance", "dlg.scoped.module.supplier_maintenance"),
)


class ScopedWorkbenchDialog(QDialog):
    """A real user-operated scoped sub-window with independent grid state."""

    def __init__(
        self,
        db: Database,
        scope: Scope,
        *,
        cost_codes: CostCodeIndex | None = None,
        dropdown_provider: Callable[[str, GridRow], list[str]] | None = None,
        fallback_summary_rows: Callable[[Scope], list[GridRow]] | None = None,
        summary_rows_provider: Callable[[Scope], list[GridRow]] | None = None,
        project_info_rows_provider: Callable[[Scope], list[GridRow]] | None = None,
        metrics_rows_provider: Callable[[Scope], list[GridRow]] | None = None,
        on_cell_edited: Callable[[str, str, str, str], None] | None = None,
        on_context_request: Callable[[str, str, object], None] | None = None,
        on_header_menu_request: Callable[[str, object], None] | None = None,
        on_module_action: Callable[[str], None] | None = None,
        cloud_authority: bool = False,
        authoritative_project_ids: Sequence[str] = (),
        on_authority_refresh: Callable[[], None] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("scoped_workbench_dialog")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.resize(1380, 780)

        self.db = db
        self.scope = scope
        self.cost_codes = cost_codes or CostCodeIndex([])
        self._cloud_authority = bool(cloud_authority)
        self._service = None if self._cloud_authority else ScopedViewService(db)
        self._project_ids = {
            str(value or "").strip()
            for value in authoritative_project_ids
            if str(value or "").strip()
        }
        if self._service is not None:
            self._project_ids = self._service.project_ids_for_scope(scope)
        self._hidden_by_mode: dict[ViewMode, set[str]] = {}
        self._base_rows: list[GridRow] = []
        self._header_filters_by_mode: dict[ViewMode, dict] = {}
        self._header_sorts_by_mode: dict[ViewMode, dict] = {}
        self._mode = ViewMode.COST_SUMMARY
        self._load_hidden_columns_for_mode(self._mode)
        self._load_header_state_for_mode(self._mode)
        self._on_cell_edited = on_cell_edited
        self._on_context_request = on_context_request
        self._on_header_menu_request = on_header_menu_request
        self._on_module_action = on_module_action
        self._fallback_summary_rows = fallback_summary_rows
        self._summary_rows_provider = summary_rows_provider
        self._project_info_rows_provider = project_info_rows_provider
        self._metrics_rows_provider = metrics_rows_provider
        self._on_authority_refresh = on_authority_refresh
        self._on_authority_repaint: Callable[[], None] | None = None
        self._on_authority_project_rows: Callable[[list[GridRow]], None] | None = None
        self._authority_preview = False
        self._authority_ready = not self._cloud_authority
        self._authority_message_state: dict[str, object] = {}
        self._authority_revision = ""
        self._authority_rows_by_mode: dict[ViewMode, list[GridRow]] = {}
        self._authority_row_positions_by_mode: dict[ViewMode, dict[str, int]] = {}
        self._authority_columns_by_mode: dict[ViewMode, list] = {}
        self._authority_context_by_mode: dict[ViewMode, dict[str, Any]] = {}
        self._rows_cache: dict[tuple, list[GridRow]] = {}
        self._i18n_listener = self.retranslate
        self._module_buttons: dict[str, QPushButton] = {}

        self.destroyed.connect(lambda *_: remove_listener(self._i18n_listener))
        add_listener(self._i18n_listener)

        self.setWindowTitle(t("dlg.scoped.title").format(scope=self.scope_label()))
        self._build_ui(dropdown_provider)
        if self._cloud_authority:
            self.set_authority_loading(
                {"message_key": "dlg.scoped.authority.loading_initial"}
            )
        else:
            self.reload_rows()

    def scope_label(self) -> str:
        labels = {
            "cost_owner": t("nav.cost_owner"),
            "project_type": t("nav.project_type"),
            "project_id": t("dlg.scoped.scope.project_id"),
        }
        key_text = "、".join(self.scope.keys())
        return f"{labels.get(self.scope.scope_type, self.scope.scope_type)}: {key_text}"

    def _scope_banner_text(self) -> str:
        return t("dlg.scoped.scope_banner").format(
            scope=self.scope_label(),
            count=len(self._project_ids),
        )

    def _build_ui(self, dropdown_provider) -> None:
        layout = QVBoxLayout(self)

        self.scope_label_widget = QLabel(self._scope_banner_text(), self)
        self.scope_label_widget.setObjectName("scoped_workbench_scope_label")
        self.scope_label_widget.setStyleSheet(
            "color:#263238;background:#F1F8E9;border:1px solid #C5E1A5;border-radius:4px;padding:5px 8px;"
        )
        layout.addWidget(self.scope_label_widget)

        nav = QHBoxLayout()
        self._buttons: dict[ViewMode, QToolButton] = {}
        for mode, key in VIEW_BUTTONS:
            btn = QToolButton(self)
            btn.setText(t(key))
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.clicked.connect(lambda _checked=False, m=mode: self.set_view_mode(m))
            nav.addWidget(btn)
            self._buttons[mode] = btn
        nav.addStretch()
        layout.addLayout(nav)

        tools = QHBoxLayout()
        self.search_edit = QLineEdit(self)
        self.search_edit.setObjectName("scoped_workbench_filter_edit")
        self.search_edit.setPlaceholderText(t("dlg.scoped.search_ph"))
        self.search_edit.textChanged.connect(self.apply_local_filter)
        self.filter_status = QLabel(t("dlg.scoped.filter.none"), self)
        self.filter_status.setObjectName("scoped_workbench_filter_status")
        self.filter_status.setStyleSheet("color:#5f6368;")
        self.sort_status = QLabel(t("dlg.scoped.sort.none"), self)
        self.sort_status.setObjectName("scoped_workbench_sort_status")
        self.sort_status.setStyleSheet("color:#5f6368;")
        self.btn_view_filters = QPushButton(t("dlg.scoped.btn.view_filters"), self)
        self.btn_view_filters.setObjectName("scoped_workbench_view_filters_btn")
        self.btn_view_filters.clicked.connect(self._show_filter_summary)
        self.btn_clear_filters = QPushButton(t("dlg.scoped.btn.clear_filters"), self)
        self.btn_clear_filters.setObjectName("scoped_workbench_clear_filters_btn")
        self.btn_clear_filters.clicked.connect(self._clear_all_filters)
        self.btn_clear_sorts = QPushButton(t("dlg.scoped.btn.clear_sorts"), self)
        self.btn_clear_sorts.setObjectName("scoped_workbench_clear_sorts_btn")
        self.btn_clear_sorts.clicked.connect(self._clear_all_sorts)
        self.btn_hide_column = QPushButton(t("dlg.scoped.btn.hide_column"), self)
        self.btn_hide_column.setObjectName("scoped_workbench_hide_column_btn")
        self.btn_hide_column.clicked.connect(self.hide_current_column)
        self.btn_reset_columns = QPushButton(t("dlg.scoped.btn.reset_columns"), self)
        self.btn_reset_columns.setObjectName("scoped_workbench_reset_columns_btn")
        self.btn_reset_columns.clicked.connect(self.reset_hidden_columns)
        self.btn_refresh = QPushButton(t("dlg.scoped.btn.refresh"), self)
        self.btn_refresh.setObjectName("scoped_workbench_refresh_btn")
        self.btn_refresh.clicked.connect(self._request_reload)
        for widget in (
            self.search_edit,
            self.filter_status,
            self.sort_status,
            self.btn_view_filters,
            self.btn_clear_filters,
            self.btn_clear_sorts,
            self.btn_hide_column,
            self.btn_reset_columns,
            self.btn_refresh,
        ):
            tools.addWidget(widget)
        layout.addLayout(tools)

        module_tools = QHBoxLayout()
        for action_id, key in MODULE_BUTTONS:
            btn = QPushButton(t(key), self)
            btn.clicked.connect(lambda _checked=False, aid=action_id: self._trigger_module_action(aid))
            module_tools.addWidget(btn)
            self._module_buttons[action_id] = btn
        module_tools.addStretch()
        layout.addLayout(module_tools)

        self.grid = Grid(dropdown_provider=dropdown_provider, parent=self)
        self.grid.setObjectName("scoped_workbench_grid")
        self.grid.cellEdited.connect(self._cell_edited)
        self.grid.contextRequest.connect(self._context_requested)
        self.grid.headerMenuRequested.connect(self._header_menu_requested)
        layout.addWidget(self.grid, 1)

        self.status_label = QLabel("", self)
        self.status_label.setObjectName("scoped_workbench_status_label")
        layout.addWidget(self.status_label)
        self._buttons[self._mode].setChecked(True)

    def set_view_mode(self, mode: ViewMode) -> None:
        self._mode = mode
        if mode in self._buttons:
            self._buttons[mode].setChecked(True)
        self._load_hidden_columns_for_mode(mode)
        self._load_header_state_for_mode(mode)
        self.reload_rows()

    @property
    def current_mode(self) -> ViewMode:
        return self._mode

    def authority_context(self, mode: ViewMode | None = None) -> dict[str, Any]:
        return {} if self._authority_preview else self.display_context(mode)

    def display_context(self, mode: ViewMode | None = None) -> dict[str, Any]:
        return dict(self._authority_context_by_mode.get(mode or self._mode, {}))

    def _request_reload(self) -> None:
        if self._cloud_authority:
            if self._on_authority_refresh is None:
                self.set_authority_unavailable(
                    {"message_key": "dlg.scoped.authority.refresh_unavailable"}
                )
                return
            self.retain_readable_bundle()
            self._on_authority_refresh()
            return
        self.reload_rows()

    @staticmethod
    def _authority_state(value: object, *, fallback_key: str) -> dict[str, object]:
        if isinstance(value, dict) and str(value.get("message_key") or ""):
            return {
                "message_key": str(value["message_key"]),
                "params": dict(value.get("params") or {}),
            }
        return {"message_key": fallback_key, "params": {}}

    def _authority_message_text(self) -> str:
        state = dict(self._authority_message_state or {})
        key = str(state.get("message_key") or "dlg.scoped.authority.unavailable")
        return t(key).format(**dict(state.get("params") or {}))

    def retain_readable_bundle(self) -> bool:
        if not self._cloud_authority or not self._authority_ready:
            return False
        if not self._authority_preview:
            self._authority_preview = True
            self.grid.grid_model().set_business_read_only(True)
            self.reload_rows()
        return True

    def set_authority_loading(self, message: object) -> None:
        if not self._cloud_authority:
            return
        self._authority_ready = False
        self._authority_message_state = self._authority_state(
            message,
            fallback_key="dlg.scoped.authority.loading",
        )
        self._authority_rows_by_mode = {}
        self._authority_row_positions_by_mode = {}
        self._authority_columns_by_mode = {}
        self._authority_context_by_mode = {}
        self._rows_cache.clear()
        self._set_authority_controls_enabled(False)
        self.reload_rows()

    def set_authority_unavailable(self, message: object) -> None:
        if not self._cloud_authority:
            return
        self._authority_ready = False
        self._authority_message_state = self._authority_state(
            message,
            fallback_key="dlg.scoped.authority.unavailable",
        )
        self._authority_rows_by_mode = {}
        self._authority_row_positions_by_mode = {}
        self._authority_columns_by_mode = {}
        self._authority_context_by_mode = {}
        self._rows_cache.clear()
        self._set_authority_controls_enabled(False)
        self.reload_rows()

    def set_authoritative_bundle(
        self,
        *,
        rows_by_mode: dict[ViewMode, Sequence[GridRow]],
        columns_by_mode: dict[ViewMode, Sequence] | None,
        context_by_mode: dict[ViewMode, dict[str, Any]],
        project_ids: Sequence[str],
        revision: str,
        read_only: bool = False,
    ) -> None:
        if not self._cloud_authority:
            raise RuntimeError("authoritative bundle requires cloud-authority mode")
        required = {mode for mode, _label_key in VIEW_BUTTONS}
        if set(rows_by_mode) != required or set(context_by_mode) != required:
            raise ValueError("scoped authority bundle is incomplete")
        self._authority_rows_by_mode = {}
        self._authority_row_positions_by_mode = {}
        for mode in required:
            rows, positions = [], {}
            # Build stable candidate lookup in the existing materialization pass,
            # not a new scan on each search or local edit repaint.
            for row in rows_by_mode[mode]:
                positions[row.row_id] = len(rows)
                rows.append(row)
            self._authority_rows_by_mode[mode] = rows
            self._authority_row_positions_by_mode[mode] = positions
        self._authority_columns_by_mode = {
            mode: list(columns)
            for mode, columns in dict(columns_by_mode or {}).items()
            if mode in required
        }
        self._authority_context_by_mode = {
            mode: dict(context_by_mode[mode]) for mode in required
        }
        self._project_ids = {
            str(value or "").strip()
            for value in project_ids
            if str(value or "").strip()
        }
        self._authority_revision = str(revision or "")
        if not self._authority_revision:
            raise ValueError("scoped authority bundle revision binding is required")
        self._authority_message_state = {}
        self._authority_preview = read_only
        self.grid.grid_model().set_business_read_only(read_only)
        self._authority_ready = True
        self._rows_cache.clear()
        self._set_authority_controls_enabled(True)
        self.reload_rows()

    def _set_authority_controls_enabled(self, enabled: bool) -> None:
        for button in self._buttons.values():
            button.setEnabled(bool(enabled))
        for button in self._module_buttons.values():
            button.setEnabled(bool(enabled))
        self.search_edit.setEnabled(bool(enabled))
        self.btn_view_filters.setEnabled(bool(enabled))
        self.btn_clear_filters.setEnabled(bool(enabled))
        self.btn_clear_sorts.setEnabled(bool(enabled))
        self.btn_hide_column.setEnabled(bool(enabled))
        self.btn_reset_columns.setEnabled(bool(enabled))
        self.btn_refresh.setEnabled(True)

    def reload_rows(self) -> None:
        if self._service is not None:
            self._project_ids = self._service.project_ids_for_scope(self.scope)
        rows = self._rows_for_mode(self._mode)
        self._base_rows = rows
        hidden = self._hidden_by_mode.setdefault(self._mode, set())
        authority_columns = self._authority_columns_by_mode.get(self._mode)
        if authority_columns is not None:
            self.grid.set_matrix_columns(
                [
                    replace(column, editable=False) if self._authority_preview else column
                    for column in authority_columns
                    if column.key not in hidden
                ]
            )
        elif self._mode in {ViewMode.COST_SUMMARY, ViewMode.PROJECT_INFO}:
            self.grid.set_view_mode(self._mode, hidden_keys=hidden)
        else:
            self.grid.set_matrix_columns(_readonly_columns(self._mode, hidden))
        self.scope_label_widget.setText(self._scope_banner_text())
        if self._cloud_authority and not self._authority_ready:
            self.status_label.setText(self._authority_message_text())
            self.status_label.setStyleSheet("color:#b3261e;font-weight:bold;")
        else:
            self.status_label.setStyleSheet("")
        self.apply_local_filter()

    def apply_local_filter(self) -> None:
        rows = list(self._base_rows)
        if self._cloud_authority and self._authority_ready and self._on_authority_project_rows is not None:
            # Only matching proposals replace rows in this existing local copy.
            # Both header filters and text search see effective local values.
            self._on_authority_project_rows(rows)
        rows = self._apply_header_state_to_rows(rows)
        query = self.search_edit.text().strip().casefold()
        if query:
            rows = [
                row
                for row in rows
                if query in " ".join(str(value) for value in row.cells.values()).casefold()
            ]
        self.grid.set_rows(rows)
        self._update_filter_sort_labels(len(rows))
        self._update_header_markers()
        if self._cloud_authority and self._authority_ready and self._on_authority_repaint is not None:
            # Local repaint only, after row-count/status text. No read or save.
            self._on_authority_repaint()

    def _header_filters(self) -> dict:
        return self._header_filters_by_mode.setdefault(self._mode, {})

    def _header_sorts(self) -> dict:
        return self._header_sorts_by_mode.setdefault(self._mode, {})

    def _header_menu_requested(self, col_key: str, global_pos) -> None:
        if self._on_header_menu_request is not None:
            self._on_header_menu_request(col_key, global_pos)
            return
        self._show_header_menu(col_key, global_pos)

    def _show_header_menu(self, col_key: str, global_pos) -> None:
        from PyQt6.QtWidgets import QDialog

        from costflow.views.excel_header_menu import SORT_NONE, ExcelHeaderMenu
        from costflow.views.grid_columns import COLUMN_BY_KEY

        col = COLUMN_BY_KEY.get(col_key)
        if col is None:
            for grid_col in self.grid.grid_model().columns():
                if grid_col.key == col_key:
                    col = grid_col
                    break
        if col is None:
            return
        # Bug①：列筛选递进 (Excel/WPS)。候选值取自"已通过其它列筛选"的行。
        candidate_rows = self._base_rows
        try:
            from costflow.services.grid_filter_sort import cascading_rows

            column_keys = {c.key for c in self.grid.grid_model().columns()}
            candidate_rows = cascading_rows(
                self._base_rows, self._header_filters(), col_key, column_keys=column_keys
            )
        except Exception as e:
            print(f"scoped header menu cascade warning: {e}")
        values = []
        seen = set()
        for row in candidate_rows:
            value = str(row.cells.get(col_key, "") or "")
            if value in seen:
                continue
            seen.add(value)
            values.append(value)
        current_sort = self._header_sorts().get(col_key, SORT_NONE)
        dlg = ExcelHeaderMenu(
            col_key,
            col.label,
            values,
            current_sort=current_sort,
            current_spec=self._header_filters().get(col_key),
            parent=self,
        )
        dlg.position_at(global_pos)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        spec = dlg.result_spec()
        filters = self._header_filters()
        sorts = self._header_sorts()
        if spec.cleared or spec.is_empty():
            filters.pop(col_key, None)
            sorts.pop(col_key, None)
        else:
            filters[col_key] = spec
            if spec.sort:
                sorts[col_key] = spec.sort
            else:
                sorts.pop(col_key, None)
        self._persist_header_state_for_mode(self._mode)
        self.apply_local_filter()

    def _apply_header_state_to_rows(self, rows: list[GridRow]) -> list[GridRow]:
        from costflow.services.grid_filter_sort import apply_header_state_to_rows

        filters = self._header_filters()
        sorts = self._header_sorts()
        column_keys = {c.key for c in self.grid.grid_model().columns()}
        return apply_header_state_to_rows(
            rows,
            filters,
            sorts,
            column_keys=column_keys,
        )

    def _update_header_markers(self) -> None:
        marked = set(self._header_filters().keys()) | set(self._header_sorts().keys())
        try:
            self.grid.set_marked_header_keys(marked)
        except Exception:
            pass

    def _update_filter_sort_labels(self, visible_count: int | None = None) -> None:
        if visible_count is None:
            visible_count = self.grid.grid_model().rowCount()
        parts: list[str] = []
        if self.search_edit.text().strip():
            parts.append(t("dlg.scoped.filter.part_text"))
        header_filters = self._header_filters()
        if header_filters:
            parts.append(t("dlg.scoped.filter.part_header").format(count=len(header_filters)))
        if not parts:
            self.filter_status.setText(t("dlg.scoped.filter.none"))
            self.filter_status.setStyleSheet("color:#5f6368;")
        else:
            self.filter_status.setText(t("dlg.scoped.filter.active").format(parts=" · ".join(parts)))
            self.filter_status.setStyleSheet("color:#1A3A6C;font-weight:bold;")
        sorts = self._header_sorts()
        if not sorts:
            self.sort_status.setText(t("dlg.scoped.sort.none"))
            self.sort_status.setStyleSheet("color:#5f6368;")
        else:
            cols = self.grid.grid_model().columns()
            label_by_key = {c.key: c.label for c in cols}
            sort_parts = []
            for i, (key, direction) in enumerate(sorts.items(), start=1):
                arrow = "▲" if direction != "desc" else "▼"
                sort_parts.append(f"{i}.{column_title(key, label_by_key.get(key, key))}{arrow}")
            self.sort_status.setText(t("dlg.scoped.sort.active").format(parts=" → ".join(sort_parts)))
            self.sort_status.setStyleSheet("color:#1A3A6C;font-weight:bold;")
        if not (self._cloud_authority and not self._authority_ready):
            self.status_label.setText(
                (t("status.cloud.last_known_readonly") + " " if self._authority_preview else "") + t("dlg.scoped.status").format(
                    view=t(f"view.{self._mode.value}", self._mode.value),
                    visible=visible_count,
                    total=len(self._base_rows),
                )
            )

    def _show_filter_summary(self) -> None:
        lines: list[str] = []
        query = self.search_edit.text().strip()
        if query:
            lines.append(t("dlg.scoped.summary.text_filter").format(query=query))
        header_filters = self._header_filters()
        if header_filters:
            cols = self.grid.grid_model().columns()
            label_by_key = {c.key: c.label for c in cols}
            lines.append(t("dlg.scoped.summary.header_filter_count").format(count=len(header_filters)))
            for key in header_filters:
                lines.append(f"  · {column_title(key, label_by_key.get(key, key))}")
        sorts = self._header_sorts()
        if sorts:
            cols = self.grid.grid_model().columns()
            label_by_key = {c.key: c.label for c in cols}
            sort_parts = []
            for i, (key, direction) in enumerate(sorts.items(), start=1):
                arrow = t("dlg.scoped.sort.asc") if direction != "desc" else t("dlg.scoped.sort.desc")
                sort_parts.append(f"{i}.{column_title(key, label_by_key.get(key, key))}{arrow}")
            lines.append(t("dlg.scoped.summary.header_sort").format(parts=" → ".join(sort_parts)))
        if not lines:
            QMessageBox.information(self, t("dlg.scoped.summary.title"), t("dlg.scoped.summary.empty"))
            return
        QMessageBox.information(self, t("dlg.scoped.summary.title"), "\n".join(lines))

    def _clear_all_filters(self) -> None:
        self.search_edit.blockSignals(True)
        try:
            self.search_edit.clear()
        finally:
            self.search_edit.blockSignals(False)
        self._header_filters_by_mode[self._mode] = {}
        self._persist_header_state_for_mode(self._mode)
        self.apply_local_filter()

    def _clear_all_sorts(self) -> None:
        self._header_sorts_by_mode[self._mode] = {}
        self._persist_header_state_for_mode(self._mode)
        self.apply_local_filter()

    def sort_visible_rows(self) -> None:
        """Legacy helper — prefer column-header sort menu."""
        columns = self.grid.grid_model().columns()
        if not columns:
            return
        key = columns[0].key
        sorts = self._header_sorts()
        sorts[key] = "asc" if sorts.get(key) == "desc" else "asc"
        self.apply_local_filter()

    def hide_current_column(self) -> None:
        index = self.grid.currentIndex()
        columns = self.grid.grid_model().columns()
        if not index.isValid() or not (0 <= index.column() < len(columns)):
            QMessageBox.information(
                self,
                t("dlg.scoped.hide_column.title"),
                t("dlg.scoped.hide_column.prompt"),
            )
            return
        self._hidden_by_mode.setdefault(self._mode, set()).add(columns[index.column()].key)
        self._persist_hidden_columns(self._mode)
        self.reload_rows()

    def retranslate(self) -> None:
        self.setWindowTitle(t("dlg.scoped.title").format(scope=self.scope_label()))
        self.scope_label_widget.setText(self._scope_banner_text())
        for mode, key in VIEW_BUTTONS:
            btn = self._buttons.get(mode)
            if btn is not None:
                btn.setText(t(key))
        self.search_edit.setPlaceholderText(t("dlg.scoped.search_ph"))
        self.btn_view_filters.setText(t("dlg.scoped.btn.view_filters"))
        self.btn_clear_filters.setText(t("dlg.scoped.btn.clear_filters"))
        self.btn_clear_sorts.setText(t("dlg.scoped.btn.clear_sorts"))
        self.btn_hide_column.setText(t("dlg.scoped.btn.hide_column"))
        self.btn_reset_columns.setText(t("dlg.scoped.btn.reset_columns"))
        self.btn_refresh.setText(t("dlg.scoped.btn.refresh"))
        for action_id, key in MODULE_BUTTONS:
            btn = self._module_buttons.get(action_id)
            if btn is not None:
                btn.setText(t(key))
        if hasattr(self.grid, "retranslate_headers"):
            try:
                self.grid.retranslate_headers()
            except Exception:
                pass
        self._update_filter_sort_labels()
        if self._cloud_authority and not self._authority_ready:
            self.status_label.setText(self._authority_message_text())

    def hide_selected_columns(self, fallback_col_key: str = "") -> None:
        model = self.grid.grid_model()
        selected = self.grid.selectionModel().selectedIndexes()
        keys = {
            model.columns()[ix.column()].key
            for ix in selected
            if ix.isValid() and 0 <= ix.column() < len(model.columns())
        }
        if not keys and fallback_col_key:
            keys = {fallback_col_key}
        if not keys:
            return
        self._hidden_by_mode.setdefault(self._mode, set()).update(keys)
        self._persist_hidden_columns(self._mode)
        self.reload_rows()

    def reset_hidden_columns(self) -> None:
        self._hidden_by_mode[self._mode] = set()
        self._persist_hidden_columns(self._mode)
        self.reload_rows()

    def _load_hidden_columns_for_mode(self, mode: ViewMode) -> None:
        from costflow.services.project_views import ColumnPreferenceService

        view_key = scoped_column_view_key(self.scope, mode)
        hidden = set(ColumnPreferenceService(self.db).hidden_columns("local", view_key))
        self._hidden_by_mode[mode] = hidden

    def _load_header_state_for_mode(self, mode: ViewMode) -> None:
        from costflow.services.project_views import ColumnPreferenceService

        view_key = scoped_column_view_key(self.scope, mode)
        filters, sorts = ColumnPreferenceService(self.db).header_channel("local", view_key)
        self._header_filters_by_mode[mode] = dict(filters)
        self._header_sorts_by_mode[mode] = dict(sorts)

    def _persist_header_state_for_mode(self, mode: ViewMode) -> None:
        from costflow.services.project_views import ColumnPreferenceService

        view_key = scoped_column_view_key(self.scope, mode)
        ColumnPreferenceService(self.db).set_header_channel(
            "local",
            view_key,
            header_filters=self._header_filters_by_mode.get(mode, {}),
            header_sorts=self._header_sorts_by_mode.get(mode, {}),
        )

    def _persist_hidden_columns(self, mode: ViewMode) -> None:
        from costflow.services.project_views import ColumnPreferenceService

        view_key = scoped_column_view_key(self.scope, mode)
        hidden = self._hidden_by_mode.get(mode, set())
        ColumnPreferenceService(self.db).set_hidden_columns("local", view_key, hidden)

    def _rows_for_mode(self, mode: ViewMode) -> list[GridRow]:
        if self._cloud_authority:
            if not self._authority_ready:
                return []
            return list(self._authority_rows_by_mode.get(mode, ()))
        from costflow.services.cache_coordinator import CacheCoordinator

        revision = CacheCoordinator(self.db).current_revision("scoped")
        cache_key = (mode.value, revision, self.scope.scope_type, self.scope.keys())
        cached = self._rows_cache.get(cache_key)
        if cached is not None:
            return cached
        rows = self._build_rows_for_mode(mode)
        self._rows_cache[cache_key] = rows
        return rows

    def _build_rows_for_mode(self, mode: ViewMode) -> list[GridRow]:
        if self._cloud_authority:
            return list(self._authority_rows_by_mode.get(mode, ()))
        if mode == ViewMode.COST_SUMMARY:
            if self._summary_rows_provider is not None:
                return self._summary_rows_provider(self.scope)
            rows = build_cost_summary_rows(
                self.db,
                filters=self._cost_summary_filter(),
                include_unconfirmed=False,
            )
            if not rows and self._fallback_summary_rows is not None:
                fallback_rows = self._fallback_summary_rows(self.scope)
                return _scoped_confirmed_summary_rows(fallback_rows)
            return _scoped_confirmed_summary_rows(rows)
        if mode == ViewMode.PROJECT_INFO:
            if self._project_info_rows_provider is not None:
                return self._project_info_rows_provider(self.scope)
            return [
                row
                for row in build_project_info_rows(self.db)
                if str(row.raw_cells.get("project_id") or "") in self._project_ids
            ]
        if mode == ViewMode.METRICS and self._metrics_rows_provider is not None:
            return self._metrics_rows_provider(self.scope)
        presenter = UnifiedAnalysisPresenter(self.db, self.cost_codes)
        method = {
            ViewMode.FLOW: "build_flow_view",
            ViewMode.COST_CODE: "build_cost_code_view",
            ViewMode.SUPPLIER: "build_supplier_view",
            ViewMode.METRICS: "build_cost_metrics_view",
            ViewMode.FEE_CATEGORY: "build_fee_category_view",
        }.get(mode)
        if method is None:
            return []
        if self._service is None:
            return []
        view = self._service.analysis_view(self.scope, presenter, method)
        rows = [
            _analysis_to_grid_row(row, mode, self.cost_codes)
            for row in _flatten_analysis_rows(view.rows)
        ]
        return rows

    def _cost_summary_filter(self) -> CostSummaryFilter:
        keys = frozenset(self.scope.keys())
        if self.scope.scope_type == "cost_owner":
            return CostSummaryFilter(cost_owners=keys)
        if self.scope.scope_type == "project_type":
            return CostSummaryFilter(project_types=keys)
        return CostSummaryFilter(project_ids=keys)

    def _cell_edited(self, row_id: str, col_key: str, old: str, new: str) -> None:
        if self._on_cell_edited is not None and not self._authority_preview:
            self._on_cell_edited(row_id, col_key, old, new)
            if not self._cloud_authority:
                self.reload_rows()

    def _context_requested(self, row_id: str, col_key: str, pos: object) -> None:
        if self._on_context_request is not None:
            self._on_context_request(row_id, col_key, pos)

    def _trigger_module_action(self, action_id: str) -> None:
        if self._on_module_action is not None:
            self._on_module_action(action_id)
            return
        QMessageBox.information(
            self,
            t("dlg.scoped.title").format(scope=self.scope_label()),
            t('scoped.action_unavailable.message'),
        )


def _scoped_confirmed_summary_rows(rows: Sequence[GridRow]) -> list[GridRow]:
    """Drop global unconfirmed token rows from scoped cost-summary views."""
    confirmed: list[GridRow] = []
    for row in rows:
        if str(row.row_id).startswith("summary-unconfirmed:"):
            continue
        section = str((row.raw_cells or {}).get("section") or "")
        if section == "unconfirmed":
            continue
        confirmed.append(row)
    return confirmed


def _flatten_analysis_rows(rows: Sequence[Any]) -> list[Any]:
    flattened: list[Any] = []
    for row in rows:
        flattened.append(row)
        flattened.extend(_flatten_analysis_rows(row.children))
    return flattened


def _analysis_to_grid_row(
    row: Any,
    mode: ViewMode,
    cost_codes: CostCodeIndex | None = None,
) -> GridRow:
    values = dict(row.values or {})
    cells = {key: "" if value is None else str(value) for key, value in values.items()}
    aliases, unmatched_keys = _aliases_for_mode(values, mode, cost_codes)
    cells.update(aliases)
    project_id = str(values.get("project_id") or values.get("summary_project_id") or "")
    grid_row = GridRow(
        row_id=f"scoped-{mode.value}-{row.row_key}",
        record_id=-1,
        level=0 if row.children else 1,
        is_group=bool(row.children),
        background="#F6F8FA" if row.children else "#FFFFFF",
        cells=cells,
        raw_cells={**values, "project_id": project_id, "section": row.section},
    )
    for key in unmatched_keys:
        grid_row.cell_backgrounds[key] = ui_colors.RECOGNITION_UNMATCHED
    return grid_row


def _cost_code_display(
    raw: object,
    description: object = "",
    cost_codes: CostCodeIndex | None = None,
) -> tuple[str, bool]:
    """Return visible code+English text without changing the raw identity."""

    display = format_cost_code_display(
        raw,
        description,
        descriptions_by_code=(cost_codes.by_code if cost_codes is not None else None),
    )
    return display.text, display.matched


def _aliases_for_mode(
    values: dict[str, Any],
    mode: ViewMode,
    cost_codes: CostCodeIndex | None = None,
) -> tuple[dict[str, str], set[str]]:
    unmatched: set[str] = set()
    scope_code = str(values.get("scope_cost_code") or values.get("cost_code") or "")
    scope_description = str(
        values.get("cost_code_description")
        or values.get("scope_cost_code_description")
        or ""
    )
    scope_display, scope_matched = _cost_code_display(
        scope_code,
        scope_description,
        cost_codes,
    )
    flow_code = str(values.get("flow_cost_code") or "")
    common = {
        "project_name": str(values.get("project_name") or values.get("project_id") or ""),
        "flow_detail": " | ".join(
            str(values.get(key) or "") for key in ("flow_reason", "flow_details") if values.get(key)
        ),
        "sw_cost_code": flow_code,
        "flow_amount": _display(values.get("flow_amount")),
        "split_amount": _display(values.get("split_amount")),
        "request_no": str(values.get("request_no") or ""),
        "flow_type": str(values.get("flow_type") or ""),
        "flow_status": str(values.get("flow_status") or ""),
        "payee": str(values.get("vendor_name") or ""),
    }
    if mode == ViewMode.COST_CODE:
        common.update(
            {
                "cc_code": scope_display,
                "cc_desc": str(values.get("cost_code_description") or ""),
                "cc_desc_zh": str(values.get("cost_code_description_zh") or ""),
                "bg_amount": _display(values.get("bg_amount")),
                "subject_dynamic_cost": _display(
                    values.get("subject_dynamic_cost")
                ),
                "subject_incurred_dynamic_cost": _display(
                    values.get("subject_incurred_dynamic_cost")
                ),
                "subject_unincurred_dynamic_cost": _display(
                    values.get("subject_unincurred_dynamic_cost")
                ),
                "subject_budget_overrun": _display(
                    values.get("subject_budget_overrun")
                ),
                "subject_budget_surplus": _display(
                    values.get("subject_budget_surplus")
                ),
                "subject_contract_names": str(
                    values.get("subject_contract_names") or ""
                ),
                "subject_contract_amount": str(
                    values.get("subject_contract_amount") or ""
                ),
            }
        )
        if scope_code and not scope_matched:
            unmatched.add("cc_code")
    elif mode == ViewMode.SUPPLIER:
        common.update(
            {
                "vendor_id": str(values.get("vendor_id") or ""),
                "supplier_name": str(values.get("vendor_name") or ""),
                "supplier_flow_count": _display(values.get("flow_count")),
                "supplier_project_split_amounts": _display(values.get("split_amount")),
            }
        )
    elif mode == ViewMode.METRICS:
        common.update(
            {
                "metric_cc_code": scope_display,
                "metric_cc_desc": scope_description,
                "metric_area": _display(values.get("area")),
                "metric_budget_amount": _display(values.get("budget_amount")),
                "metric_dynamic_cost": _display(values.get("dynamic_cost")),
                "budget_unit_metric": _display(values.get("budget_unit_metric")),
                "dynamic_unit_metric": _display(values.get("dynamic_unit_metric")),
            }
        )
        if scope_code and not scope_matched:
            unmatched.add("metric_cc_code")
    elif mode == ViewMode.FEE_CATEGORY:
        common.update(
            {
                "fee_category": str(values.get("fee_category") or ""),
                "fee_cc_code": scope_display,
                "fee_cc_desc_zh": str(
                    values.get("cost_code_description_zh") or ""
                ),
                "fee_budget_amount": _display(
                    values.get("fee_budget_amount")
                ),
                "fee_incurred_dynamic_cost": _display(
                    values.get("fee_incurred_dynamic_cost")
                ),
                # A scoped window must not revive forecast values from a legacy
                # cached analysis row. Fee categories own budget/incurred only.
                "fee_unincurred_dynamic_cost": "",
                "fee_dynamic_cost": "",
                "fee_budget_overrun": "",
                "fee_budget_surplus": "",
            }
        )
        if scope_code and not scope_matched:
            unmatched.add("fee_cc_code")
    return common, unmatched


def _display(value: Any) -> str:
    if value is None:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{number:,.2f}"


def _readonly_columns(mode: ViewMode, hidden: set[str]):
    return [replace(column, editable=False) for column in visible_columns(mode, hidden)]
