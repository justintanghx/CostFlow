"""Language-complete application close confirmation dialog."""

from __future__ import annotations

from PyQt6.QtWidgets import QMessageBox, QWidget

from costflow.services.i18n import t


def confirm_application_close(parent: QWidget) -> bool:
    """Return ``True`` only when the user explicitly confirms application exit."""

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle(t("close.confirm.title"))
    box.setText(t("close.confirm.text"))
    box.setStandardButtons(
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
    )
    box.setDefaultButton(QMessageBox.StandardButton.No)

    yes_button = box.button(QMessageBox.StandardButton.Yes)
    no_button = box.button(QMessageBox.StandardButton.No)
    if yes_button is not None:
        yes_button.setText(t("common.yes"))
    if no_button is not None:
        no_button.setText(t("common.no"))

    result = box.exec()
    return result in (
        QMessageBox.StandardButton.Yes,
        QMessageBox.StandardButton.Yes.value,
    )
