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


class SourceRowDataDialog(QDialog):
    """Display one server-authoritative raw/canonical source record."""

    cancel_requested = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Source Row")
        self.resize(780, 620)
        layout = QVBoxLayout(self)
        self.status_label = QLabel("Loading authoritative source row…", self)
        layout.addWidget(self.status_label)
        self.tree = QTreeWidget(self)
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["Field", "Value"])
        self.tree.setEditTriggers(QTreeWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.tree, 1)
        controls = QHBoxLayout()
        controls.addStretch(1)
        self.cancel_button = QPushButton("Cancel", self)
        self.cancel_button.clicked.connect(self.cancel_requested)
        controls.addWidget(self.cancel_button)
        close_button = QPushButton("Close", self)
        close_button.clicked.connect(self.close)
        controls.addWidget(close_button)
        layout.addLayout(controls)

    def set_payload(self, payload: dict[str, Any]) -> None:
        self.tree.clear()
        for key in (
            "source_type",
            "record_key",
            "url",
            "revision",
            "projection_revision",
            "content_hash",
        ):
            self._item(self.tree.invisibleRootItem(), key, payload.get(key))
        for section_key, label in (
            ("raw_fields", "Raw fields"),
            ("canonical_fields", "Canonical fields"),
            ("provenance", "Provenance"),
            ("recognition", "Recognition"),
        ):
            parent = QTreeWidgetItem([label, ""])
            self.tree.addTopLevelItem(parent)
            value = payload.get(section_key)
            if isinstance(value, dict):
                for key, item in value.items():
                    self._item(parent, str(key), item)
            elif isinstance(value, list):
                for index, item in enumerate(value, start=1):
                    self._item(parent, str(index), item)
            parent.setExpanded(True)
        self.status_label.setText("Loaded authoritative source row")
        self.cancel_button.setEnabled(False)
        self.tree.resizeColumnToContents(0)

    def set_error(self, message: str) -> None:
        self.status_label.setText(f"Source row unavailable: {message}")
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
        ("All sources", ()),
        ("Speed Lark", ("speed_lark",)),
        ("Payment Lark", ("payment_lark",)),
        ("Ramp", ("ramp",)),
    )

    def __init__(self, *, project_id: str, parent=None) -> None:
        super().__init__(parent)
        self.project_id = str(project_id or "")
        self._next_cursor = ""
        self.setWindowTitle(f"Project Source Data — {self.project_id}")
        self.resize(980, 650)
        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("Source:", self))
        self.source_filter = QComboBox(self)
        for label, sources in self._SOURCE_FILTERS:
            self.source_filter.addItem(label, sources)
        self.source_filter.currentIndexChanged.connect(self.request_first_page)
        toolbar.addWidget(self.source_filter)
        self.status_label = QLabel("Ready", self)
        toolbar.addWidget(self.status_label, 1)
        layout.addLayout(toolbar)
        self.table = QTableWidget(self)
        self.table.setColumnCount(8)
        self.table.setHorizontalHeaderLabels(
            ["Source", "Record key", "Project", "Cost code", "Payee", "Amount", "Link", "Hash"]
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self.table, 1)
        controls = QHBoxLayout()
        controls.addStretch(1)
        self.next_button = QPushButton("Next page", self)
        self.next_button.setEnabled(False)
        self.next_button.clicked.connect(self.request_next_page)
        controls.addWidget(self.next_button)
        self.cancel_button = QPushButton("Cancel", self)
        self.cancel_button.clicked.connect(self.cancel_requested)
        controls.addWidget(self.cancel_button)
        close_button = QPushButton("Close", self)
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
        self.status_label.setText("Loading authoritative project source data…")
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
                row.get("content_hash"),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem("" if value is None else str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row_index, column, item)
        self._next_cursor = str(payload.get("next_cursor") or "")
        self.next_button.setEnabled(bool(payload.get("has_more") and self._next_cursor))
        self.cancel_button.setEnabled(False)
        self.status_label.setText(
            f"Loaded {len(rows)} rows at revision {payload.get('projection_revision') or ''}"
        )

    def set_error(self, message: str) -> None:
        self.status_label.setText(f"Project source data unavailable: {message}")
        self.next_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
