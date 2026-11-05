"""Inspect preserved inputs without replaying rejected or uncertain commands."""

import json

from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from costflow.services.i18n import t


class QueuedEditsDialog(QDialog):
    def __init__(self, history):
        super().__init__(history.window)
        self.history = history
        self.identity = history._scope()
        self.setWindowTitle(t("drafts.title"))
        layout = QVBoxLayout(self)
        explanation = QLabel(t("drafts.explanation"), self)
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        self.choices = QComboBox(self)
        layout.addWidget(self.choices)
        self.value = QPlainTextEdit(self)
        self.value.setReadOnly(True)
        layout.addWidget(self.value)
        copy = QPushButton(t("drafts.copy"), self)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.value.toPlainText()))
        layout.addWidget(copy)
        self.cancel = QPushButton(t("drafts.cancel"), self)
        self.cancel.clicked.connect(self.cancel_selected)
        layout.addWidget(self.cancel)
        self.records = []
        self.choices.currentIndexChanged.connect(self.show_selected)
        history.changed.connect(self.refresh_identity)
        self.reload()
        self.resize(560, 350)

    def refresh_identity(self):
        if self.identity != self.history._scope() or self.history.window.__dict__.get("_v2_cloud_session_loss_applied"):
            self.records = []
            self.choices.clear()
            self.value.clear()
            self.reject()
        else:
            self.reload()

    def reload(self):
        self.choices.clear()
        try:
            self.records = (self.history.store.drafts(self.identity[:2])
                            if self.identity is not None and self.identity == self.history._scope() else [])
        except Exception:
            self.records = []
            self.value.setPlainText(t("status.cloud.draft_store_failed"))
            self.cancel.setEnabled(False)
            return
        for record in self.records:
            from costflow.app.controllers.cloud_authority import _localized_mutation_field

            context = record["context"]
            field = _localized_mutation_field(context.get("field_key") or "") or t("undo_history.fallback_edit")
            self.choices.addItem(f"{field} · {context.get('row_id') or ''} — {t('drafts.' + record['status'])}")
        self.show_selected()

    def show_selected(self, *_args):
        position = self.choices.currentIndex()
        record = self.records[position] if 0 <= position < len(self.records) else None
        value = record["context"].get("proposed_value") if record else None
        if record and len(record["commands"]) > 1:
            value = json.dumps([{t("undo_history.fallback_edit"): item["field_key"], "row": item["entity_id"],
                                 "value": item["payload"].get("new_value")} for item in record["commands"]],
                               ensure_ascii=False, indent=2)
        self.value.setPlainText(str(value) if value is not None else "")
        from costflow.services.queued_edits import draft_record

        waiting = self.history.window.__dict__.get("_v2_cloud_mutation_queue") or ()
        self.cancel.setEnabled(bool(record and len(record["commands"]) == 1 and self.identity == self.history._scope()
            and any(draft_record(item, "queued")["id"] == record["id"] for item in waiting)))

    def cancel_selected(self):
        position = self.choices.currentIndex()
        if self.identity == self.history._scope() and 0 <= position < len(self.records):
            self.history.window._v2_cancel_queued_edit(self.records[position]["id"])
        self.reload()
