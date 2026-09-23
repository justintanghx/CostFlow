"""Native controls for private ledger matching intent and exact allocations."""
from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow.services.financial_ledger import money
from costflow.services.financial_ledger_decisions import make_decision
from costflow.services.i18n import t


class LedgerDecisionEditor(QWidget):
    def __init__(self, dialog):
        super().__init__(dialog)
        self.dialog = dialog
        self.current_decision = None
        self._loading, self._dirty = False, False
        outer = QVBoxLayout(self)
        self.state = QLabel(t("ledger.decision_no_selection"), self)
        self.state.setWordWrap(True)
        outer.addWidget(self.state)
        form = QFormLayout()
        self.basis = QComboBox(self)
        for key in ("recognized", "ledger", "custom"):
            self.basis.addItem(t("ledger.decision_" + key), key)
        self.custom = QLineEdit(self)
        self.custom.setPlaceholderText("0.00")
        basis_row = QHBoxLayout()
        basis_row.addWidget(self.basis)
        basis_row.addWidget(self.custom)
        form.addRow(t("ledger.decision_basis"), basis_row)
        self.cross_project = QCheckBox(t("ledger.decision_cross"), self)
        form.addRow(self.cross_project)
        self.recipient_confirm = QCheckBox(t("ledger.decision_recipient_confirm"), self)
        form.addRow(self.recipient_confirm)
        self.allocations = QTableWidget(0, 2, self)
        self.allocations.setHorizontalHeaderLabels([t("ledger.field.leaf_id"), t("ledger.field.flow_amount")])
        self.allocations.setMaximumHeight(112)
        self.allocations.horizontalHeader().setStretchLastSection(True)
        form.addRow(t("ledger.decision_allocations_label"), self.allocations)
        outer.addLayout(form)
        actions = QHBoxLayout()
        self.buttons = {}
        for key in ("confirm", "unlink", "no_match", "exclude"):
            button = QPushButton(t("ledger.decision_" + key), self)
            button.clicked.connect(lambda _checked=False, action=key: self.apply(action))
            actions.addWidget(button)
            self.buttons[key] = button
        outer.addLayout(actions)
        self.basis.currentIndexChanged.connect(self._basis_changed)
        self._basis_changed()
        self.basis.currentIndexChanged.connect(self._mark_edited)
        self.custom.textEdited.connect(self._mark_edited)
        self.cross_project.toggled.connect(self._mark_edited)
        self.recipient_confirm.toggled.connect(self._mark_edited)
        self.allocations.itemChanged.connect(self._mark_edited)

    @property
    def dirty(self):
        return self._dirty or bool(self.current_decision and set(self.selected_leaves()) != set(self.current_decision.get("leaf_ids", [])))

    def _mark_edited(self, *_args):
        if not self._loading and self.selected_lines():
            self._dirty = True
            self.state.setText(t("ledger.decision_unconfirmed") + "\n" + getattr(self, "_state_text", ""))

    def _basis_changed(self):
        self.custom.setEnabled(self.basis.currentData() == "custom")

    def selected_lines(self):
        return [self.dialog._display_lines[index.row()].line_id
                for index in self.dialog.left.selectionModel().selectedRows() if not self.dialog.left.isRowHidden(index.row())]

    def selected_leaves(self):
        return [self.dialog.right_model.rows[index.row()]["leaf_id"]
                for index in self.dialog.right.selectionModel().selectedRows() if not self.dialog.right.isRowHidden(index.row())]

    def load_selection(self):
        self._loading, self._dirty = True, False
        ids = set(self.selected_lines())
        self.current_decision = next((d for d in self.dialog.match_decisions if set(d["line_ids"]) == ids), None)
        decision = self.current_decision or {}
        self.basis.setCurrentIndex(self.basis.findData(decision.get("cost_basis", "recognized")))
        self.custom.setText(str(decision.get("custom_amount") or ""))
        self.cross_project.setChecked(decision.get("allow_cross_project_cost") is True)
        self.recipient_confirm.setChecked(decision.get("confirm_recipient_identity") is True)
        state = t("ledger.decision_" + ("review" if decision.get("status") == "needs_review" else
                                      "confirmed" if decision else "automatic"))
        reason = decision.get("review_reason")
        self._state_text = state + ("\n" + t(reason) if reason else "") + "\n" + t("ledger.decision_private")
        self.load_leaves()
        self._loading = False

    def load_leaves(self):
        rows = {r["row_id"]: r for r in self.dialog.draft.get("candidate_rows", [])}
        saved = {item["leaf_id"]: item["amount"] for item in (self.current_decision or {}).get("allocations", [])}
        leaves = [i for i in self.selected_leaves() if i in rows
                  and rows[i]["recognized_project_id"] == self.dialog.draft["project_id"]]
        try:
            ledger = sum((line.cost for line in self.dialog._display_lines if line.line_id in set(self.selected_lines())), money("0"))
            flow = sum((money(rows[i]["split_amount"]) for i in self.selected_leaves() if i in rows), money("0"))
            totals = t("ledger.decision_selection_totals").format(lines=len(self.selected_lines()), ledger=str(ledger),
                leaves=len(self.selected_leaves()), flow=str(flow), difference=str(ledger - flow))
        except ValueError:
            totals = t("ledger.decision_bad_amount")
        self.state.setText(getattr(self, "_state_text", "") + "\n" + totals)
        blocker = QSignalBlocker(self.allocations)
        self.allocations.setRowCount(len(leaves))
        for index, leaf in enumerate(leaves):
            code = rows[leaf].get("recognized_cost_code") or ""
            identity = QTableWidgetItem(f"{code} · {leaf}" if code else leaf)
            identity.setData(Qt.ItemDataRole.UserRole, leaf)
            identity.setFlags(identity.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.allocations.setItem(index, 0, identity)
            self.allocations.setItem(index, 1, QTableWidgetItem(str(saved.get(leaf, money(rows[leaf]["split_amount"])))))

        del blocker

    def apply(self, action):
        dialog = self.dialog
        if dialog._pending_submission():
            return
        if not dialog.draft.get("complete"):
            QMessageBox.warning(dialog, t("ledger.title"), t("ledger.decision_wait"))
            return
        lines = self.selected_lines()
        if not lines:
            QMessageBox.warning(dialog, t("ledger.title"), t("ledger.decision_empty_selection"))
            return
        leaves = self.selected_leaves() if action == "confirm" else []
        allocations = [{"leaf_id": self.allocations.item(i, 0).data(Qt.ItemDataRole.UserRole),
                        "project_id": dialog.draft["project_id"], "amount": self.allocations.item(i, 1).text()}
                       for i in range(self.allocations.rowCount())] if action == "confirm" else []
        previous = self.current_decision
        try:
            value = make_decision(dialog.current_draft(), line_ids=lines, leaf_ids=leaves, action=action,
                cost_basis=self.basis.currentData() if action == "confirm" or (action == "no_match" and self.basis.currentData() == "custom") else "ledger",
                custom_amount=self.custom.text() or None, allocations=allocations,
                allow_cross_project_cost=self.cross_project.isChecked(),
                confirm_recipient_identity=self.recipient_confirm.isChecked(),
                decision_id=previous["decision_id"] if previous else None)
        except ValueError as error:
            QMessageBox.warning(dialog, t("ledger.title"), t(str(error)))
            return
        if previous:
            dialog.draft.setdefault("decision_history", []).append(dict(previous))
        dialog.match_decisions = [d for d in dialog.match_decisions if d["decision_id"] != value["decision_id"]] + [value]
        dialog.draft["phase"] = "local"
        # A new structured choice supersedes the old Ramp choice for these lines.
        incoming = {key for key, old in dialog.prior_links.items() if old in lines}
        for key in set(lines) | incoming:
            dialog.decisions.pop(key, None)
        dialog._recalculate()
        dialog.select_decision(value["decision_id"])
