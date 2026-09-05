"""Destination options for the checked, local download batch."""

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
)

from costflow.constants import (
    SAVE_MODE_COST_CODE,
    SAVE_MODE_DIRECT,
    SAVE_MODE_FLAT,
    SAVE_MODE_SUPPLIER,
)
from costflow.services.i18n import t


class DownloadOptionsDialog(QDialog):
    def __init__(self, parent=None, *, directory="", mode=SAVE_MODE_DIRECT, show_browser=False):
        super().__init__(parent)
        self.setWindowTitle(t("download.menu"))
        self.resize(560, 180)
        form = QFormLayout(self)
        self.directory = QLineEdit(directory)
        browse = QPushButton(t("download.options.browse"))
        browse.clicked.connect(self._browse)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.directory)
        folder_row.addWidget(browse)
        form.addRow(t("download.options.folder"), folder_row)
        self.mode = QComboBox()
        for key, value in (
            ("download.layout.by_lark_flow", SAVE_MODE_DIRECT),
            ("download.layout.by_cost_code_then_lark_flow", SAVE_MODE_COST_CODE),
            ("download.layout.flat", SAVE_MODE_FLAT),
            ("download.layout.by_supplier", SAVE_MODE_SUPPLIER),
        ):
            self.mode.addItem(t(key), value)
        self.mode.setCurrentIndex(max(0, self.mode.findData(mode)))
        form.addRow(t("download.options.layout"), self.mode)
        self.show_browser = QCheckBox(t("download.options.browser"))
        self.show_browser.setChecked(show_browser)
        form.addRow(self.show_browser)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        accept = buttons.button(QDialogButtonBox.StandardButton.Ok)
        accept.setText(t("download.start"))
        accept.setEnabled(bool(directory.strip()))
        self.directory.textChanged.connect(lambda value: accept.setEnabled(bool(value.strip())))
        form.addRow(buttons)

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(
            self, t("download.options.folder"), self.directory.text()
        )
        if folder:
            self.directory.setText(folder)
