"""Read-only row and project source-data dialogs."""

from __future__ import annotations

import json
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from costflow.services.error_guard import safe_error_message as _ui_error_message
from costflow.services.i18n import t


class SourceRowDataDialog(QDialog):
    """Display one server-authoritative raw/canonical source record."""

    cancel_requested = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("dlg.source_row.title"))
        self.resize(780, 620)
        layout = QVBoxLayout(self)
        self.status_label = QLabel(t("dlg.source_row.loading"), self)
        layout.addWidget(self.status_label)
        self.tree = QTreeWidget(self)
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels([t("dlg.source_data.field"), t("dlg.source_data.value")])
        self.tree.setEditTriggers(QTreeWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.tree, 1)
        controls = QHBoxLayout()
        controls.addStretch(1)
        self.cancel_button = QPushButton(t("common.cancel"), self)
        self.cancel_button.clicked.connect(self.cancel_requested)
        controls.addWidget(self.cancel_button)
        close_button = QPushButton(t("about.close"), self)
        close_button.clicked.connect(self.close)
        controls.addWidget(close_button)
        layout.addLayout(controls)

    def set_payload(self, payload: dict[str, Any]) -> None:
        self.tree.clear()
        for key in (
            "source_type",
            "record_key",
            "url",
        ):
            self._item(self.tree.invisibleRootItem(), key, payload.get(key))
        for section_key, label_key in (
            ("raw_fields", "dlg.source_data.raw_fields"),
            ("canonical_fields", "dlg.source_data.canonical_fields"),
            ("provenance", "dlg.source_data.provenance"),
            ("recognition", "dlg.source_data.recognition"),
        ):
            parent = QTreeWidgetItem([t(label_key), ""])
            self.tree.addTopLevelItem(parent)
            value = payload.get(section_key)
            if isinstance(value, dict):
                for key, item in value.items():
                    self._item(parent, str(key), item)
            elif isinstance(value, list):
                for index, item in enumerate(value, start=1):
                    self._item(parent, str(index), item)
            parent.setExpanded(True)
        self.status_label.setText(t("dlg.source_row.loaded"))
        self.cancel_button.setEnabled(False)
        self.tree.resizeColumnToContents(0)

    def set_error(self, error: object) -> None:
        self.status_label.setText(
            _ui_error_message(
                "dlg.source_row.unavailable",
                error,
                context="source_data_dialog.SourceRowDataDialog.set_error",
            )
        )
        self.cancel_button.setEnabled(False)

    @staticmethod
    def _item(parent: QTreeWidgetItem, key: str, value: Any) -> None:
        if isinstance(value, (dict, list)):
            rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
        elif value is None:
            rendered = ""
        else:
            rendered = str(value)
        parent.addChild(QTreeWidgetItem([key, rendered]))


class ProjectSourceDataDialog(QDialog):
    """Paginated read-only records for one exact recognized project ID."""

    page_requested = pyqtSignal(str, object)
    cancel_requested = pyqtSignal()

    _SOURCE_FILTERS = (
        ("dlg.source_data.all_sources", ()),
        ("dlg.source_data.speed_lark", ("speed_lark",)),
        ("dlg.source_data.payment_lark", ("payment_lark",)),
        ("dlg.source_data.ramp", ("ramp",)),
    )

    def __init__(self, *, project_id: str, parent=None) -> None:
        super().__init__(parent)
        self.project_id = str(project_id or "")
        self._next_cursor = ""
        self.setWindowTitle(t("dlg.project_source.title").format(project=self.project_id))
        self.resize(980, 650)
        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel(t("dlg.project_source.source"), self))
        self.source_filter = QComboBox(self)
        for label_key, sources in self._SOURCE_FILTERS:
            self.source_filter.addItem(t(label_key), sources)
        self.source_filter.currentIndexChanged.connect(self.request_first_page)
        toolbar.addWidget(self.source_filter)
        self.status_label = QLabel(t("dlg.project_source.ready"), self)
        toolbar.addWidget(self.status_label, 1)
        layout.addLayout(toolbar)
        self.table = QTableWidget(self)
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels(
            [
                t("dlg.project_source.col.source"),
                t("dlg.project_source.col.record_key"),
                t("dlg.project_source.col.project"),
                t("dlg.project_source.col.cost_code"),
                t("dlg.project_source.col.payee"),
                t("dlg.project_source.col.amount"),
                t("dlg.project_source.col.link"),
            ]
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self.table, 1)
        controls = QHBoxLayout()
        controls.addStretch(1)
        self.next_button = QPushButton(t("dlg.project_source.next_page"), self)
        self.next_button.setEnabled(False)
        self.next_button.clicked.connect(self.request_next_page)
        controls.addWidget(self.next_button)
        self.cancel_button = QPushButton(t("common.cancel"), self)
        self.cancel_button.clicked.connect(self.cancel_requested)
        controls.addWidget(self.cancel_button)
        close_button = QPushButton(t("about.close"), self)
        close_button.clicked.connect(self.close)
        controls.addWidget(close_button)
        layout.addLayout(controls)

    def selected_sources(self) -> tuple[str, ...]:
        value = self.source_filter.currentData()
        return tuple(value or ())

    def request_first_page(self) -> None:
        self._request("")

    def request_next_page(self) -> None:
        if self._next_cursor:
            self._request(self._next_cursor)

    def _request(self, cursor: str) -> None:
        self.status_label.setText(t("dlg.project_source.loading"))
        self.cancel_button.setEnabled(True)
        self.next_button.setEnabled(False)
        self.page_requested.emit(str(cursor or ""), self.selected_sources())

    def set_page(self, payload: dict[str, Any]) -> None:
        rows = [row for row in payload.get("rows") or () if isinstance(row, dict)]
        self.table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            canonical = row.get("canonical_fields") or {}
            recognition = row.get("recognition") or []
            recognized = recognition[0] if recognition and isinstance(recognition[0], dict) else {}
            values = (
                row.get("source_type"),
                row.get("record_key"),
                recognized.get("project_id"),
                recognized.get("cost_code"),
                canonical.get("payee"),
                canonical.get("amount"),
                row.get("url"),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem("" if value is None else str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row_index, column, item)
        self._next_cursor = str(payload.get("next_cursor") or "")
        self.next_button.setEnabled(bool(payload.get("has_more") and self._next_cursor))
        self.cancel_button.setEnabled(False)
        self.status_label.setText(t("dlg.project_source.loaded").format(count=len(rows)))

    def set_error(self, error: object) -> None:
        self.status_label.setText(
            _ui_error_message(
                "dlg.project_source.unavailable",
                error,
                context="source_data_dialog.ProjectSourceDataDialog.set_error",
            )
        )
        self.next_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
