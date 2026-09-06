"""Explicit supplier selection and temporary project code proposals."""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from costflow.services.i18n import t
from costflow.services.supplier_recode import exact_proposed_code


class SupplierRecodeDialog(QDialog):
    confirmed = pyqtSignal(object)

    def __init__(self, groups, options, parent=None):
        super().__init__(parent)
        self.groups, self.options = groups, options
        self.setWindowTitle(t("supplier_recode.title"))
        screen = self.screen().availableGeometry()
        self.resize(min(1120, int(screen.width() * .9)), min(680, int(screen.height() * .85)))
        layout = QVBoxLayout(self)
        intro = QLabel(t("supplier_recode.intro"), self)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        controls = QHBoxLayout()
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(t("supplier_recode.filter"))
        self.search.textChanged.connect(self._filter)
        controls.addWidget(self.search, 1)
        for key, selected in (("supplier_recode.select_all", True), ("supplier_recode.clear", False)):
            button = QPushButton(t(key), self)
            button.clicked.connect(lambda _checked=False, value=selected: self._select_visible(value))
            controls.addWidget(button)
        layout.addLayout(controls)
        self.table = QTableWidget(len(groups), 6, self)
        self.table.setHorizontalHeaderLabels([t("supplier_recode." + key) for key in
                                             ("selected", "supplier", "original", "recognized", "proposed", "count")])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((65, 210, 180, 180, 230, 100)):
            self.table.setColumnWidth(column, width)
        self.proposals = []
        for row, group in enumerate(groups):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(Qt.CheckState.Unchecked)
            if not group["targets"] or group["uneditable_count"]:
                check.setFlags(Qt.ItemFlag.NoItemFlags)
                check.setToolTip(t("supplier_recode.uneditable"))
            self.table.setItem(row, 0, check)
            values = (group["supplier"], "; ".join(sorted(group["original"])),
                      "; ".join(sorted(group["recognized"])))
            for column, value in enumerate(values, 1):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(row, column, item)
            combo = QComboBox(self.table)
            combo.setEditable(True)
            combo.addItem("")
            combo.addItems(group["candidates"])
            if len(group["candidates"]) == 1:
                combo.setCurrentIndex(1)
            combo.lineEdit().setPlaceholderText(t("supplier_recode.choose"))
            self.table.setCellWidget(row, 4, combo)
            self.proposals.append(combo)
            count = QTableWidgetItem(str(len(group["targets"])))
            count.setToolTip(t("supplier_recode.off_process_count").format(count=group["off_process_count"]))
            self.table.setItem(row, 5, count)
        layout.addWidget(self.table, 1)
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(t("supplier_recode.confirm"))
        buttons.accepted.connect(self._confirm)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _filter(self, text):
        key = text.strip().casefold()
        for row, group in enumerate(self.groups):
            content = " ".join([group["supplier"], *group["original"], *group["recognized"]]).casefold()
            self.table.setRowHidden(row, key not in content)

    def _select_visible(self, selected):
        for row in range(len(self.groups)):
            item = self.table.item(row, 0)
            if not self.table.isRowHidden(row) and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                item.setCheckState(Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)

    def _confirm(self):
        changes = []
        for row, group in enumerate(self.groups):
            if self.table.item(row, 0).checkState() != Qt.CheckState.Checked:
                continue
            try:
                code = exact_proposed_code(self.proposals[row].currentText(), self.options)
            except ValueError:
                self.status_label.setText(t("supplier_recode.invalid_code") + " · " + group["supplier"])
                return
            changes.extend((identity, "recognized_cost_code", old, code) for identity, old in group["targets"] if old != code)
        if not changes:
            self.status_label.setText(t("supplier_recode.no_changes"))
            return
        self.confirmed.emit(tuple(changes))
