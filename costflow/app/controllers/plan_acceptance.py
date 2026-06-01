"""Plan consistency acceptance workbench controller mixin."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMessageBox

from costflow.services.plan_acceptance import PlanAcceptanceService
from costflow.views.plan_acceptance_dialog import PlanAcceptanceDialog


class PlanAcceptanceMixin:
    """Open and refresh the redesign plan acceptance dialog."""

    def _v2_open_plan_acceptance(self) -> None:
        dialog = getattr(self, "_plan_acceptance_dialog", None)
        if dialog is None:
            dialog = PlanAcceptanceDialog(
                evaluate_fn=lambda: PlanAcceptanceService().evaluate(self),
                open_action_fn=self._v2_dispatch_plan_acceptance_action,
                parent=self,
            )
            self._plan_acceptance_dialog = dialog
        dialog.refresh()
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _v2_dispatch_plan_acceptance_action(self, action_id: str) -> None:
        if action_id == "acceptance.open":
            self._v2_open_plan_acceptance()
            return
        if hasattr(self, "_v2_on_toolbar_action"):
            self._v2_on_toolbar_action(action_id, {})
            return
        QMessageBox.warning(
            self,
            "计划验收",
            f"无法分发动作 {action_id}：主窗未提供 _v2_on_toolbar_action。",
        )
