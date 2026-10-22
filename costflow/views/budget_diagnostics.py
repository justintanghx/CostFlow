"""Source-bound budget contribution inspection; never guesses erroneous cells."""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from costflow.services.i18n import t


class BudgetDiagnosticsDialog(QDialog):
    sourceRequested = pyqtSignal(str, int)

    def __init__(self, diagnostics, parent=None):
        super().__init__(parent)
        self.setWindowTitle(t("budget.diagnostics.title"))
        self.resize(880, 520)
        layout = QVBoxLayout(self)
        summary = QLabel(t("budget.diagnostics.summary").format(
            declared=diagnostics.get("source_declared_total", 0),
            calculated=diagnostics.get("calculated_total", 0),
            difference=diagnostics.get("difference", 0)), self)
        summary.setWordWrap(True)
        if abs(float(diagnostics.get("difference") or 0)) >= 0.01 or diagnostics.get("parent_differences"):
            summary.setStyleSheet("color: #b3261e;")
        layout.addWidget(summary)
        self.tree = QTreeWidget(self)
        self.tree.setHeaderLabels([t("budget.diagnostics.source"), t("budget.diagnostics.amount"),
                                   t("budget.diagnostics.detail"), t("budget.diagnostics.difference")])
        layout.addWidget(self.tree)
        differences = QTreeWidgetItem(self.tree, [t("budget.diagnostics.parents")])
        for item in diagnostics.get("parent_differences", []):
            parent_item = self._source_item(differences, item["source"])
            parent_item.setText(2, f'{item["calculated_total"]:,.2f}')
            parent_item.setText(3, f'{item["difference"]:+,.2f}')
            for column in range(4):
                parent_item.setForeground(column, QColor("#b3261e"))
            for child in item["children"]:
                self._source_item(parent_item, child)
        if not differences.childCount():
            QTreeWidgetItem(differences, [t("budget.diagnostics.no_attribution")])
        contributions = QTreeWidgetItem(self.tree, [t("budget.diagnostics.contributions")])
        for row in diagnostics.get("rows", []):
            item = self._source_item(contributions, row)
            item.setText(2, t("budget.diagnostics.included" if row["contributes"] else "budget.diagnostics.excluded"))
        self.tree.expandToDepth(0)
        self.tree.setColumnWidth(0, 470)
        self.tree.itemActivated.connect(self._activate)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _source_item(parent, row):
        index = row.get("row_index")
        location = t("budget.diagnostics.location").format(
            version=row.get("version_id") or "—", sheet=row.get("sheet_name") or "—",
            row=index + 1 if isinstance(index, int) else "—")
        item = QTreeWidgetItem(parent, [f'{location} | {row["cost_code"]} {row.get("description", "")}',
                                       f'{row["amount"]:,.2f}'])
        if isinstance(index, int) and index >= 0:
            item.setData(0, Qt.ItemDataRole.UserRole, (row.get("version_id", ""), index))
        item.setToolTip(0, item.text(0))
        return item

    def _activate(self, item, _column):
        source = item.data(0, Qt.ItemDataRole.UserRole)
        if source:
            self.sourceRequested.emit(*source)
            self.accept()
