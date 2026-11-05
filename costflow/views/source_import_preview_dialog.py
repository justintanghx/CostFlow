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

    @classmethod
    def project_reviews(cls, parent, pending: list[dict], projects: list[dict]):
        """Explicit choices only; unselected and stale identities remain pending."""
        import copy

        from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QPushButton

        from costflow.views.project_picker_dialog import ProjectPickerDialog

        dialog = cls(parent, t("project_review.title"), "")
        dialog.setObjectName("project_directory_review_dialog")
        dialog.review_decisions = {}
        dialog.review_entries = copy.deepcopy(pending)
        roster = {str(p["project_uid"]): p for p in projects}
        chooser = QComboBox(dialog)
        chooser.setObjectName("project_directory_review_items")
        for item in pending:
            chooser.addItem(str(item.get("standard_name") or ""))
        dialog.layout().insertWidget(0, chooser)
        actions = QHBoxLayout()
        existing = QPushButton(t("project_review.existing"), dialog)
        create = QPushButton(t("project_review.new"), dialog)
        leave = QPushButton(t("project_review.leave"), dialog)
        for button in (existing, create, leave):
            actions.addWidget(button)
        dialog.layout().insertLayout(2, actions)
        # Buttons were added by role, so use the actual AcceptRole button.
        accept = next(b for b in dialog.buttons.buttons()
                      if dialog.buttons.buttonRole(b) == QDialogButtonBox.ButtonRole.AcceptRole)
        accept.setText(t("project_review.preview"))
        accept.setEnabled(False)

        def current():
            index = chooser.currentIndex()
            return (index, pending[index]) if 0 <= index < len(pending) else (-1, {})

        def render(*_):
            index, item = current()
            decision = dialog.review_decisions.get(index)
            selected = ""
            if decision:
                selected = (t("project_review.new") if decision.get("new") else
                            str(roster.get(decision["adoption"]["entity_id"], {}).get("project_name") or ""))
            candidates = "\n".join(str(p.get("project_number") or "") + " | " +
                                    str(p.get("project_name") or "")
                                    for p in item.get("candidates", []) if isinstance(p, dict))
            dialog.details.setPlainText("\n\n".join([
                t("project_review.standard") + "\n" + str(item.get("standard_name") or ""),
                t("project_review.previous") + "\n" + str(item.get("previous_name") or ""),
                t("project_review.parent") + "\n" + str(item.get("parent_standard_name") or ""),
                t("project_review.reason") + "\n" + t("project_review.state." + str(item.get("review_state") or "pending")) + "\n" + str(item.get("reason") or ""),
                t("project_review.candidates") + "\n" + candidates,
                t("project_review.decision") + "\n" + (selected or t("project_review.leave")),
                t("project_review.explanation")]))
            actionable = item.get("actionable") is True
            existing.setEnabled(actionable and bool(roster))
            create.setEnabled(actionable and not item.get("bound_adoption"))
            leave.setEnabled(bool(decision))
            accept.setEnabled(bool(dialog.review_decisions))

        def choose_existing():
            index, item = current()
            if item.get("actionable") is not True:
                return
            picker = ProjectPickerDialog([
                {"pid": uid, "name": str(p.get("project_number") or "") + " | " +
                 str(p.get("project_name") or ""), "project_type": "", "cost_owner": ""}
                for uid, p in roster.items()], multi=False,
                title=t("project_review.existing"), parent=dialog)
            if picker.exec() != QDialog.DialogCode.Accepted:
                picker.deleteLater()
                return
            selected = picker.selected_ids()
            picker.deleteLater()
            if len(selected) != 1 or selected[0] not in roster:
                return
            uid, row = selected[0], roster[selected[0]]
            bound = item.get("bound_adoption")
            if isinstance(bound, dict) and bound.get("entity_id") == uid:
                adoption = copy.deepcopy(bound)
            else:
                adoption = {"entity_id": uid, "revision": row["master_revision"],
                            "source_values": {"project_name": row["project_name"],
                                              "project_number": row.get("project_number") or ""}}
            decision = {"identity": copy.deepcopy(item["identity"]), "adoption": adoption}
            if isinstance(bound, dict) and bound.get("entity_id") == uid:
                decision["confirm_source_identity"] = True
            dialog.review_decisions[index] = decision
            render()

        def choose_new():
            index, item = current()
            if item.get("actionable") is not True or item.get("bound_adoption"):
                return
            if QMessageBox.question(dialog, t("project_review.new"),
                    t("project_review.new_confirm").format(name=item.get("standard_name") or ""),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            dialog.review_decisions[index] = {"identity": copy.deepcopy(item["identity"]), "new": True}
            render()

        def clear():
            dialog.review_decisions.pop(chooser.currentIndex(), None)
            render()

        chooser.currentIndexChanged.connect(render)
        existing.clicked.connect(choose_existing)
        create.clicked.connect(choose_new)
        leave.clicked.connect(clear)
        dialog.review_selection = lambda: [
            (pending[i]["origin_run_id"], copy.deepcopy(entry), pending[i])
            for i, entry in sorted(dialog.review_decisions.items())]
        render()
        return dialog

