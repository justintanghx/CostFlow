"""Cloud-authoritative parent source record and complete sibling-leaf dialog."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow.services.error_guard import record_error_diagnostic
from costflow.services.i18n import add_listener, remove_listener, t
from costflow.views.grid import Grid
from costflow.views.grid_columns import GridRow, ViewMode


class ParentFullRowDialog(QDialog):
    """Show a read-only source parent above its editable authoritative leaves."""

    def __init__(
        self,
        *,
        dropdown_provider=None,
        on_cell_edited: Callable[[str, str, str, str], None] | None = None,
        on_context_request: Callable[[str, str, object], None] | None = None,
        on_authority_refresh: Callable[[], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("parent_full_row_dialog")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.resize(1380, 780)
        self._on_cell_edited = on_cell_edited
        self._on_context_request = on_context_request
        self._on_authority_refresh = on_authority_refresh
        self._authority_context: dict[str, Any] = {}
        self._source: dict[str, Any] = {}
        self._status_key = "dlg.parent_full_row.loading"
        self._status_params: dict[str, Any] = {}
        self._status_diagnostics_id = ""
        self._i18n_listener = self.retranslate

        layout = QVBoxLayout(self)
        self.status_label = QLabel(self)
        self.status_label.setObjectName("parent_full_row_status")
        layout.addWidget(self.status_label)

        splitter = QSplitter(Qt.Orientation.Vertical, self)
        parent_panel = QWidget(splitter)
        parent_layout = QVBoxLayout(parent_panel)
        self.parent_label = QLabel(parent_panel)
        self.parent_label.setStyleSheet("font-weight:bold;")
        parent_layout.addWidget(self.parent_label)
        self.parent_tree = QTreeWidget(parent_panel)
        self.parent_tree.setObjectName("parent_full_row_source")
        self.parent_tree.setColumnCount(2)
        self.parent_tree.setEditTriggers(QTreeWidget.EditTrigger.NoEditTriggers)
        parent_layout.addWidget(self.parent_tree)
        splitter.addWidget(parent_panel)

        leaf_panel = QWidget(splitter)
        leaf_layout = QVBoxLayout(leaf_panel)
        self.leaf_label = QLabel(leaf_panel)
        self.leaf_label.setStyleSheet("font-weight:bold;")
        leaf_layout.addWidget(self.leaf_label)
        self.grid = Grid(dropdown_provider=dropdown_provider, parent=leaf_panel)
        self.grid.setObjectName("parent_full_row_leaf_grid")
        self.grid.cellEdited.connect(self._cell_edited)
        self.grid.contextRequest.connect(self._context_requested)
        leaf_layout.addWidget(self.grid, 1)
        splitter.addWidget(leaf_panel)
        splitter.setSizes([250, 500])
        layout.addWidget(splitter, 1)

        controls = QHBoxLayout()
        controls.addStretch(1)
        self.refresh_button = QPushButton(self)
        self.refresh_button.clicked.connect(self.request_authority_refresh)
        controls.addWidget(self.refresh_button)
        self.close_button = QPushButton(self)
        self.close_button.clicked.connect(self.close)
        controls.addWidget(self.close_button)
        layout.addLayout(controls)

        self.destroyed.connect(lambda *_: remove_listener(self._i18n_listener))
        add_listener(self._i18n_listener)
        self.retranslate()
        self.set_authority_loading()

    @property
    def current_mode(self) -> ViewMode:
        return ViewMode.FLOW

    def authority_context(self, mode: ViewMode | None = None) -> dict[str, Any]:
        if mode not in {None, ViewMode.FLOW}:
            return {}
        return dict(self._authority_context)

    def set_authority_loading(self, message: object | None = None) -> None:
        self._authority_context = {}
        # Keep the last verified rows visible while revalidation is in flight.
        # The grid is disabled, so stale rows cannot dispatch a mutation.
        if not self.grid.grid_model().rows():
            self._source = {}
            self.parent_tree.clear()
            self.grid.apply_authoritative_rows(rows=[], mode=ViewMode.FLOW, flat_layout=True)
        self.grid.setEnabled(False)
        self._set_status_message(
            message,
            fallback_key="dlg.parent_full_row.loading",
            error=False,
        )
        self.refresh_button.setEnabled(False)

    def set_authority_unavailable(self, message: object) -> None:
        self._authority_context = {}
        # A failed refresh must be visible and non-destructive: retain the last
        # verified display, but keep it disabled until a successful read.
        self.grid.setEnabled(False)
        self._set_status_message(
            message,
            fallback_key="dlg.parent_full_row.unavailable",
            error=True,
        )
        self.refresh_button.setEnabled(True)

    def set_authoritative_record(
        self,
        *,
        source: Mapping[str, Any],
        snapshot: object,
        rows: Sequence[GridRow],
        row_metadata: Mapping[str, Mapping[str, Any]],
    ) -> None:
        clean_source = dict(source)
        source_key = str(clean_source.get("source_type") or "").strip()
        record_key = str(clean_source.get("record_key") or "").strip()
        revision = str(getattr(snapshot, "revision", "") or "").strip()
        clean_rows = list(rows)
        clean_metadata = {
            str(row_id): dict(metadata)
            for row_id, metadata in row_metadata.items()
        }
        if not source_key or not record_key or not revision or not clean_rows:
            raise ValueError("authoritative parent-row bundle is incomplete")
        if set(clean_metadata) != {str(row.row_id) for row in clean_rows}:
            raise ValueError("authoritative parent-row metadata is incomplete")
        for row in clean_rows:
            raw = dict(row.raw_cells or {})
            metadata = clean_metadata[str(row.row_id)]
            if (
                row.is_group
                or raw.get("is_leaf") is False
                or str(row.source_key or raw.get("source_key") or "") != source_key
                or str(row.record_key or raw.get("record_key") or "") != record_key
                or str(metadata.get("entity_type") or "") != "split_row"
                or str(metadata.get("entity_id") or "")
                != str(row.source_row_id or raw.get("row_id") or row.row_id)
            ):
                raise ValueError("authoritative parent-row leaf identity is invalid")
        self._source = clean_source
        self._authority_context = {
            "snapshot": snapshot,
            "row_metadata": clean_metadata,
        }
        self._render_parent_source()
        self.grid.apply_authoritative_rows(
            rows=clean_rows,
            mode=ViewMode.FLOW,
            flat_layout=True,
        )
        self.grid.setEnabled(True)
        self._status_key = "dlg.parent_full_row.loaded"
        self._status_params = {"count": len(clean_rows), "revision": revision}
        self._status_diagnostics_id = ""
        self._render_status()
        self.status_label.setStyleSheet("color:#137333;font-weight:bold;")
        self.refresh_button.setEnabled(True)

    def request_authority_refresh(self) -> None:
        if self._on_authority_refresh is None:
            self.set_authority_unavailable(
                {"message_key": "dlg.scoped.authority.refresh_unavailable"}
            )
            return
        self.set_authority_loading(
            {"message_key": "dlg.parent_full_row.refreshing"}
        )
        self._on_authority_refresh()

    def parent_text(self) -> str:
        values: list[str] = []

        def visit(item: QTreeWidgetItem) -> None:
            values.extend((item.text(0), item.text(1)))
            for index in range(item.childCount()):
                visit(item.child(index))

        for index in range(self.parent_tree.topLevelItemCount()):
            visit(self.parent_tree.topLevelItem(index))
        return "\n".join(values)

    def retranslate(self) -> None:
        self.setWindowTitle(t("ui.chrome.parent_row_content"))
        self.parent_label.setText(t("dlg.parent_full_row.parent"))
        self.leaf_label.setText(t("dlg.parent_full_row.leaves"))
        self.parent_tree.setHeaderLabels(
            [t("dlg.source_data.field"), t("dlg.source_data.value")]
        )
        self.refresh_button.setText(t("common.refresh"))
        self.close_button.setText(t("about.close"))
        self._render_status()

    def _render_parent_source(self) -> None:
        self.parent_tree.clear()
        for key in ("source_type", "record_key", "url"):
            self._add_item(self.parent_tree.invisibleRootItem(), key, self._source.get(key))
        for section_key, label_key in (
            ("raw_fields", "dlg.source_data.raw_fields"),
            ("canonical_fields", "dlg.source_data.canonical_fields"),
            ("provenance", "dlg.source_data.provenance"),
            ("recognition", "dlg.source_data.recognition"),
        ):
            section = QTreeWidgetItem([t(label_key), ""])
            self.parent_tree.addTopLevelItem(section)
            value = self._source.get(section_key)
            if isinstance(value, Mapping):
                for key, item in value.items():
                    self._add_item(section, str(key), item)
            elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                for index, item in enumerate(value, start=1):
                    self._add_item(section, str(index), item)
            section.setExpanded(True)
        self.parent_tree.resizeColumnToContents(0)

    @staticmethod
    def _add_item(parent: QTreeWidgetItem, key: str, value: Any) -> None:
        if isinstance(value, (Mapping, list, tuple)):
            rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
        elif value is None:
            rendered = ""
        else:
            rendered = str(value)
        parent.addChild(QTreeWidgetItem([key, rendered]))

    def _cell_edited(self, row_id: str, col_key: str, old: str, new: str) -> None:
        if self._on_cell_edited is not None:
            self._on_cell_edited(row_id, col_key, old, new)

    def _context_requested(self, row_id: str, col_key: str, pos: object) -> None:
        if self._on_context_request is not None:
            self._on_context_request(row_id, col_key, pos)

    def _set_status_message(
        self,
        message: object | None,
        *,
        fallback_key: str,
        error: bool,
    ) -> None:
        if isinstance(message, Mapping) and str(message.get("message_key") or ""):
            self._status_key = str(message["message_key"])
            self._status_params = dict(message.get("params") or {})
            self._status_diagnostics_id = ""
        elif message is not None and error:
            self._status_key = fallback_key
            self._status_params = {}
            self._status_diagnostics_id = record_error_diagnostic(
                message,
                context="parent_full_row_dialog.set_authority_unavailable",
            )
        else:
            self._status_key = fallback_key
            self._status_params = {}
            self._status_diagnostics_id = ""
        self._render_status()
        self.status_label.setStyleSheet(
            "color:#b3261e;font-weight:bold;" if error else "color:#5f6368;"
        )

    def _render_status(self) -> None:
        text = t(self._status_key).format(**self._status_params)
        if self._status_diagnostics_id:
            text = f"{text} ({self._status_diagnostics_id})"
        self.status_label.setText(text)
