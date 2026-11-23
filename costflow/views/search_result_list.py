"""Qt result list that formats only the visible cells of a complete search."""
from array import array
from collections.abc import Sequence

from PyQt6.QtCore import QAbstractListModel, QModelIndex, Qt
from PyQt6.QtWidgets import QHeaderView, QListWidgetItem, QTableView


class CellMatches(Sequence):
    """Complete row-major positions with stable row and column identities."""

    def __init__(self, rows, columns):
        self.rows = rows
        self.columns = columns
        self.positions = array("Q")

    def __len__(self):
        return len(self.positions)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        row, column = divmod(self.positions[index], len(self.columns))
        return ("v2", self.rows[row].row_id, self.columns[column].key)

    def __eq__(self, other):
        if not isinstance(other, Sequence):
            return NotImplemented
        return len(self) == len(other) and all(a == b for a, b in zip(self, other, strict=True))

    def label(self, index):
        from costflow.services.i18n import t
        from costflow.text_utils import clean_text
        from costflow.views.grid_columns import column_title

        row, column = divmod(self.positions[index], len(self.columns))
        col = self.columns[column]
        return t("search.result.row").format(row_number=row + 1, column=column_title(col.key, col.label),
            value=clean_text(self.rows[row].cells.get(col.key, ""))[:120])


class _ResultModel(QAbstractListModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.entries = []
        self.format_match = None

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.entries)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        if self.format_match is None:
            return self.entries[index.row()].data(role)
        if role == Qt.ItemDataRole.UserRole:
            return self.entries[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return self.format_match(index.row())
        return None


class SearchResultList(QTableView):
    def __init__(self):
        super().__init__()
        self.results = _ResultModel(self)
        self.setModel(self.results)
        # One fixed-height column keeps publication proportional to the visible
        # rows even when a full-range search returns tens of thousands of hits.
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.horizontalHeader().hide()
        self.horizontalHeader().setStretchLastSection(True)
        header = self.verticalHeader()
        header.hide()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setDefaultSectionSize(max(header.minimumSectionSize(), self.fontMetrics().height() + 6))

    def set_matches(self, matches, format_match):
        self.results.beginResetModel()
        self.results.entries = matches
        self.results.format_match = format_match
        self.results.endResetModel()
        self.executeDelayedItemsLayout()

    def clear(self):
        self.set_matches([], None)

    def count(self):
        return len(self.results.entries)

    def setCurrentRow(self, index):
        self.setCurrentIndex(self.results.index(index))

    def addItem(self, entry):
        if isinstance(entry, str):
            entry = QListWidgetItem(entry)
        pos = self.count()
        self.results.beginInsertRows(QModelIndex(), pos, pos)
        self.results.entries.append(entry)
        self.results.endInsertRows()

    def item(self, position):
        if not 0 <= position < self.count():
            return None
        if self.results.format_match is None:
            return self.results.entries[position]
        index = self.results.index(position)
        item = QListWidgetItem(index.data(Qt.ItemDataRole.DisplayRole))
        item.setData(Qt.ItemDataRole.UserRole, index.data(Qt.ItemDataRole.UserRole))
        return item
