"""Value checklist for the column filter. Qt asks for the visible indexes only."""
from PyQt6.QtCore import QAbstractListModel, QEvent, QModelIndex, Qt
from PyQt6.QtWidgets import QHeaderView, QPushButton, QTableView

from costflow.services.i18n import t


class _Choice:
    """One checklist entry. Selection belongs to the value even while filtered out."""

    __slots__ = ("model", "value", "label", "folded")

    def __init__(self, model, value, empty_label):
        self.model = model
        self.value = value
        self.label = value or empty_label
        self.folded = self.label.lower()

    def text(self):
        return self.label

    def data(self, role):
        if role == Qt.ItemDataRole.UserRole:
            return self.value
        if role == Qt.ItemDataRole.CheckStateRole:
            return self.checkState()
        if role == Qt.ItemDataRole.DisplayRole:
            return self.label
        return None

    def checkState(self):
        return Qt.CheckState.Checked if self.value in self.model.checked else Qt.CheckState.Unchecked

    def setCheckState(self, state):
        self.model.check_value(self.value, state == Qt.CheckState.Checked)

    def isHidden(self):
        return self.model.query not in self.folded


class _ChoiceModel(QAbstractListModel):
    def __init__(self, values, selected, parent):
        super().__init__(parent)
        self.candidates = set(values)
        self.empty_label = t("filter.empty_value")
        self.choices = sorted(self.candidates)
        self.visible = self.choices
        self.query = ""
        self.checked = self.candidates.copy() if selected is None else self.candidates.intersection(selected)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid():
            value = self.visible[index.row()]
            if role == Qt.ItemDataRole.DisplayRole:
                return value or self.empty_label
            if role == Qt.ItemDataRole.CheckStateRole:
                return Qt.CheckState.Checked if value in self.checked else Qt.CheckState.Unchecked
            if role == Qt.ItemDataRole.UserRole:
                return value
        return None

    def flags(self, index):
        return super().flags(index) | Qt.ItemFlag.ItemIsUserCheckable if index.isValid() else Qt.ItemFlag.NoItemFlags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if not index.isValid() or role != Qt.ItemDataRole.CheckStateRole:
            return False
        self.check_value(self.visible[index.row()], Qt.CheckState(value) == Qt.CheckState.Checked)
        return True

    def check_value(self, value, checked):
        if (value in self.checked) != checked:
            if checked:
                self.checked.add(value)
            else:
                self.checked.discard(value)
            self.refresh_checks()

    def refresh_checks(self):
        if self.visible:
            self.dataChanged.emit(self.index(0), self.index(len(self.visible) - 1), [Qt.ItemDataRole.CheckStateRole])

    def search(self, text):
        query = text.lower()
        if query == self.query:
            return
        source = self.visible if query.startswith(self.query) else self.choices
        visible = [entry for entry in source if query in (entry or self.empty_label).lower()] if query else self.choices
        self.beginResetModel()
        self.query = query
        self.visible = visible
        self.endResetModel()


class HeaderValueList(QTableView):
    def __init__(self, values, selected, parent, only_callback):
        super().__init__(parent)
        self.choices = _ChoiceModel(values, selected, self)
        self._items = {}
        # One fixed-height column gives Qt direct access to any visible index,
        # including the last candidate, without laying out the whole checklist.
        self.setModel(self.choices)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.horizontalHeader().hide()
        self.horizontalHeader().setStretchLastSection(True)
        header = self.verticalHeader()
        header.hide()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setDefaultSectionSize(max(header.minimumSectionSize(), self.fontMetrics().height() + 6))
        self.setMouseTracking(True)
        self._hover_item = None
        self._only_btn = QPushButton(t("ui.chrome.only_this"), self.viewport())
        self._only_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._only_btn.hide()
        self._only_btn.clicked.connect(lambda: self._hover_item and only_callback(self._hover_item))
        self.entered.connect(self._show_only)
        self.verticalScrollBar().valueChanged.connect(self._hide_only)
        self.choices.modelReset.connect(self._hide_only)

    def count(self):
        return len(self.choices.choices)

    def item(self, index):
        item = self._items.get(index)
        if item is None:
            item = self._items[index] = _Choice(self.choices, self.choices.choices[index], self.choices.empty_label)
        return item

    def _hide_only(self, *_):
        self._hover_item = None
        self._only_btn.hide()

    def _show_only(self, index):
        rect = self.visualRect(index)
        self._hover_item = _Choice(self.choices, self.choices.visible[index.row()], self.choices.empty_label)
        self._only_btn.setGeometry(self.viewport().width() - 66, rect.top(), 62, min(rect.height(), 20))
        self._only_btn.show()
        self._only_btn.raise_()

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.Leave and hasattr(self, "_only_btn"):
            self._hide_only()
        return super().viewportEvent(event)

    def mouseReleaseEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and index.isValid():
            value = self.choices.visible[index.row()]
            self.choices.check_value(value, value not in self.choices.checked)
            event.accept()
            return
        super().mouseReleaseEvent(event)
