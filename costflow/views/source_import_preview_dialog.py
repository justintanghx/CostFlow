"""Bounded source-import previews with an always-reachable decision row."""

from PyQt6.QtCore import QSize
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
)

from costflow.services.i18n import t


class SourceImportPreviewDialog(QDialog):
    def __init__(self, parent, title: str, text: str, *, confirm: bool = True):
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        self.details = QPlainTextEdit(self)
        self.details.setReadOnly(True)
        self.details.setPlainText(text)
        layout.addWidget(self.details, 1)
        self.buttons = QDialogButtonBox(self)
        if confirm:
            accept = self.buttons.addButton(
                t("common.ok"), QDialogButtonBox.ButtonRole.AcceptRole
            )
            accept.setAutoDefault(False)
        cancel = self.buttons.addButton(
            t("common.cancel") if confirm else t("common.close"),
            QDialogButtonBox.ButtonRole.RejectRole,
        )
        cancel.setDefault(True)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        available = self.screen().availableGeometry()
        maximum = QSize(max(1, available.width() - 32), max(1, available.height() - 64))
        self.setMaximumSize(maximum)
        self.resize(QSize(760, 620).boundedTo(maximum))

    @classmethod
    def question(cls, parent, title, text, *_buttons):
        """Retain the existing source lifecycle's Yes/Cancel decision contract."""
        dialog = cls(parent, title, text)
        result = dialog.exec()
        dialog.deleteLater()
        return (
            QMessageBox.StandardButton.Yes
            if result == QDialog.DialogCode.Accepted
            else QMessageBox.StandardButton.Cancel
        )

    @classmethod
    def warning(cls, parent, title, text):
        dialog = cls(parent, title, text, confirm=False)
        dialog.exec()
        dialog.deleteLater()
