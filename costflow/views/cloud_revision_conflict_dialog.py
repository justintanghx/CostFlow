"""Explicit user resolution for authoritative cloud revision conflicts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from costflow.services.cloud_runtime import CloudRuntimeConflictError
from costflow.services.i18n import t


class ConflictDecision(StrEnum):
    """A conflict is never resolved implicitly."""

    USE_CLOUD = "use_cloud"
    OVERRIDE = "override"
    CANCEL = "cancel"


class CloudRevisionConflictDialog(QDialog):
    """Show the authoritative value and require one explicit user decision."""

    def __init__(
        self,
        conflict: CloudRuntimeConflictError,
        proposed_value: Any,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.conflict = conflict
        self.proposed_value = proposed_value
        self.decision = ConflictDecision.CANCEL
        self.setWindowTitle(t("dlg.cloud_conflict.title"))
        self.setModal(True)
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        explanation = QLabel(t("dlg.cloud_conflict.explanation"), self)
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        details = QFormLayout()
        self.cloud_value_label = QLabel(_display_value(conflict.current_value), self)
        self.cloud_value_label.setWordWrap(True)
        self.proposed_value_label = QLabel(_display_value(proposed_value), self)
        self.proposed_value_label.setWordWrap(True)
        details.addRow(t("dlg.cloud_conflict.cloud_value"), self.cloud_value_label)
        details.addRow(t("dlg.cloud_conflict.proposed_value"), self.proposed_value_label)
        details.addRow(
            t("dlg.cloud_conflict.modified_by"),
            QLabel(conflict.modified_by or "—", self),
        )
        details.addRow(
            t("dlg.cloud_conflict.modified_at"),
            QLabel(conflict.modified_at or "—", self),
        )
        if conflict.diagnostics_id:
            details.addRow(
                t("dlg.cloud_conflict.diagnostics_id"),
                QLabel(conflict.diagnostics_id, self),
            )
        layout.addLayout(details)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel, parent=self)
        self.use_cloud_button = QPushButton(t("dlg.cloud_conflict.use_cloud"), self)
        self.override_button = QPushButton(t("dlg.cloud_conflict.override"), self)
        buttons.addButton(self.use_cloud_button, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(self.override_button, QDialogButtonBox.ButtonRole.DestructiveRole)
        self.use_cloud_button.clicked.connect(self._use_cloud)
        self.override_button.clicked.connect(self._override)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _use_cloud(self) -> None:
        self.decision = ConflictDecision.USE_CLOUD
        self.accept()

    def _override(self) -> None:
        self.decision = ConflictDecision.OVERRIDE
        self.accept()

    def reject(self) -> None:
        self.decision = ConflictDecision.CANCEL
        super().reject()


def resolve_cloud_revision_conflict(
    parent: QWidget | None,
    conflict: CloudRuntimeConflictError,
    proposed_value: Any,
) -> ConflictDecision:
    """Run the explicit resolution surface and return the user's decision."""
    dialog = CloudRevisionConflictDialog(conflict, proposed_value, parent)
    dialog.exec()
    return dialog.decision


def _display_value(value: Any) -> str:
    if isinstance(value, Mapping):
        if isinstance(value.get("preferences"), Mapping):
            return t("dlg.cloud_conflict.display_settings")
        for key in ("value", "new_value", "project_name", "name", "label"):
            candidate = value.get(key)
            if candidate is not None and (
                isinstance(candidate, (str, bytes, bytearray))
                or not isinstance(candidate, (Mapping, Sequence))
            ):
                return _display_value(candidate)
        return t("dlg.cloud_conflict.structured_value")
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        visible = [
            _display_value(item)
            for item in value[:8]
            if not isinstance(item, (Mapping, Sequence))
        ]
        return "、".join(visible) if visible else t("dlg.cloud_conflict.structured_value")
    if value is None:
        return "空"
    return str(value)
