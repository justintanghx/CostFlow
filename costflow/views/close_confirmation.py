"""Language-complete application close confirmation dialog."""

from __future__ import annotations

from copy import deepcopy

from PyQt6.QtWidgets import QMessageBox, QWidget

from costflow.services.i18n import t


def confirm_application_close(parent: QWidget) -> bool:
    """Return ``True`` only when the user explicitly confirms application exit."""

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle(t("close.confirm.title"))
    box.setText(t("close.confirm.text"))
    if parent.__dict__.get("_v2_cloud_unsaved_edits"):
        box.setInformativeText(t("close.confirm.unsaved_input"))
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


class UnsavedUpdateExitGuard:
    """Confirm only unapproved memory input across one update's async boundaries."""

    def __init__(self, parent: QWidget) -> None:
        self._parent = parent
        self._approved: dict = {}

    def confirm(self) -> bool:
        """Never save, replay, or discard proposals; a newer input needs a new Yes."""

        while True:
            current = deepcopy(self._parent.__dict__.get("_v2_cloud_unsaved_edits") or {})
            if all(
                key in self._approved and self._approved[key] == entry
                for key, entry in current.items()
            ):
                return True
            if not confirm_application_close(self._parent):
                return False
            # The dialog runs a nested event loop. Only the snapshot taken before
            # it opened is approved, never edits that arrived while it was open.
            self._approved.update(current)
