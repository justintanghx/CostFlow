"""Bounded local ledger mapping and recipient-level comparison workbench."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from datetime import UTC
from decimal import Decimal

from PyQt6.QtCore import (
    QAbstractTableModel,
    QItemSelectionModel,
    QModelIndex,
    QSize,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from costflow.services.financial_ledger import (
    MATCHED,
    MISMATCH,
    NEW_COST_STATUSES,
    PENDING,
    FlowGroup,
    PaymentLine,
    compare_ledger,
    comparison_text,
    prior_line_candidates,
    recipient_key,
)
from costflow.services.financial_ledger_decisions import (
    CATEGORIES,
    USER_EXCLUDED,
    accounting_unavailable,
    category,
    decision_comparisons,
    revalidate_decisions,
)
from costflow.services.financial_ledger_import import (
    LEDGER_FIELDS,
    OPTIONAL_CODE_FIELD,
    SheetMapping,
)
from costflow.services.i18n import current_language, t
from costflow.views.financial_ledger_decisions import LedgerDecisionEditor


def _bound(dialog, width, height):
    available = dialog.screen().availableGeometry()
    maximum = QSize(max(1, available.width() - 32), max(1, available.height() - 64))
    dialog.setMaximumSize(maximum)
    dialog.resize(QSize(width, height).boundedTo(maximum))


class LedgerMappingDialog(QDialog):
    def __init__(self, path, parent=None):
        super().__init__(parent)
        from openpyxl import load_workbook

        self.setWindowTitle(t("ledger.import"))
        self.path = path
        self.mappings = []
        # Read a bounded header sample only; full row parsing runs in a worker.
        book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            self._sheets = {
                sheet.title: (sheet.max_row or 1, sheet.max_column or 1, tuple(
                    tuple(cell.value for cell in row) for row in sheet.iter_rows(
                        max_row=min(sheet.max_row or 1, 10), max_col=min(sheet.max_column or 1, 256),
                    )
                )) for sheet in book.worksheets
            }
        finally:
            book.close()
        outer = QVBoxLayout(self)
        hint = QLabel(t("ledger.range_help"), self)
        hint.setWordWrap(True)
        outer.addWidget(hint)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        body = QWidget(scroll)
        form = QFormLayout(body)
        self.mode = QComboBox(body)
        self.mode.addItem(t("ledger.partial"), "partial")
        self.mode.addItem(t("ledger.complete"), "complete")
        form.addRow(t("ledger.mode"), self.mode)
        self.sheet = QComboBox(body)
        self.sheet.addItems(list(self._sheets))
        form.addRow(t("ledger.sheet"), self.sheet)
        self.header, self.start, self.end = (QSpinBox(body) for _ in range(3))
        for spin in (self.header, self.start, self.end):
            spin.setRange(1, 1048576)
        form.addRow(t("ledger.header"), self.header)
        form.addRow(t("ledger.start"), self.start)
        form.addRow(t("ledger.end"), self.end)
        self.columns = {}
        for field in (*LEDGER_FIELDS, OPTIONAL_CODE_FIELD):
            combo = QComboBox(body)
            combo.setEditable(True)
            combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            self.columns[field] = combo
            form.addRow(t("ledger.field." + field), combo)
        self.sheet.currentTextChanged.connect(self._sheet_changed)
        self.header.valueChanged.connect(self._refresh_headers)
        self.selected_ranges = QListWidget(body)
        self.selected_ranges.setMaximumHeight(88)
        form.addRow(self.selected_ranges)
        actions = QHBoxLayout()
        add = QPushButton(t("ledger.add_sheet"), body)
        remove = QPushButton(t("ledger.remove_sheet"), body)
        add.clicked.connect(self._add_mapping)
        remove.clicked.connect(self._remove_mapping)
        actions.addWidget(add)
        actions.addWidget(remove)
        form.addRow(actions)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        buttons = QDialogButtonBox(self)
        self.analyze = buttons.addButton(t("ledger.analyze"), QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(t("common.cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._accept_mappings)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self._sheet_changed()
        _bound(self, 780, 690)

    def _sheet_changed(self):
        rows, _, samples = self._sheets[self.sheet.currentText()]
        header = max(range(len(samples)), key=lambda index: sum(
            isinstance(value, str) and not value.startswith("=") for value in samples[index]
        ), default=0) + 1
        self.header.setValue(header)
        self.start.setValue(min(header + 1, 1048576))
        self.end.setValue(max(header + 1, rows))
        self._refresh_headers()

    def _refresh_headers(self):
        from openpyxl.utils import get_column_letter

        _, columns, samples = self._sheets[self.sheet.currentText()]
        index = self.header.value() - 1
        headers = samples[index] if index < len(samples) else ()
        guesses = {
            "ledger_type": {"type", "流水类型"}, "payment_date": {"date", "支付时间"},
            "raw_amount": {"expense", "amount", "支付金额"}, "category": {"category"},
            "category2": {"sub-category 1"}, "payee": {"payee", "收款单位"},
            "flow_no": {"lark request no.", "流程编号"}, "bank_card": {"bank card no."},
            "raw_cost_code": {"cost code", "科目代码"},
        }
        for field, combo in self.columns.items():
            combo.clear()
            combo.addItem(t("ledger.unmapped"), 0)
            for column in range(1, min(columns, 256) + 1):
                value = str(headers[column - 1] or "") if column <= len(headers) else ""
                combo.addItem(f"{get_column_letter(column)} · {value}", column)
                if value.strip().casefold() in guesses.get(field, set()):
                    combo.setCurrentIndex(column)

    def _current_mapping(self):
        from openpyxl.utils import column_index_from_string

        columns = {}
        for field, combo in self.columns.items():
            if combo.currentIndex() >= 0:
                column = int(combo.currentData() or 0)
            else:
                column = column_index_from_string(combo.currentText().strip().upper())
            if column:
                columns[field] = column
        if not columns.get("raw_amount") or self.start.value() > self.end.value():
            raise ValueError(t("ledger.range_help"))
        if self.start.value() <= self.header.value() <= self.end.value():
            raise ValueError(t("ledger.range_help"))
        return SheetMapping(self.sheet.currentText(), self.start.value(), self.end.value(), columns)

    def _add_mapping(self):
        try:
            mapping = self._current_mapping()
            if any(old.sheet == mapping.sheet and max(old.start_row, mapping.start_row)
                   <= min(old.end_row, mapping.end_row) for old in self.mappings):
                raise ValueError(t("ledger.range_help"))
        except ValueError as error:
            QMessageBox.warning(self, t("ledger.title"), str(error))
            return False
        self.mappings.append(mapping)
        self.selected_ranges.addItem(f"{mapping.sheet} · {mapping.start_row}–{mapping.end_row}")
        return True

    def _remove_mapping(self):
        index = self.selected_ranges.currentRow()
        if index >= 0:
            self.mappings.pop(index)
            self.selected_ranges.takeItem(index)

    def _accept_mappings(self):
        if self.mappings or self._add_mapping():
            self.accept()


class LedgerTableModel(QAbstractTableModel):
    def __init__(self, columns, parent=None):
        super().__init__(parent)
        self.columns = columns
        self.rows = []

    def replace_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole:
            if orientation == Qt.Orientation.Horizontal:
                return t("ledger.field." + self.columns[section])
            return str(section + 1)
        if role == Qt.ItemDataRole.ToolTipRole and orientation == Qt.Orientation.Vertical:
            return self.rows[section].get("tooltip", "")
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return str(row.get(self.columns[index.column()], ""))
        if role == Qt.ItemDataRole.ToolTipRole:
            return row.get("tooltip", "")
        if role == Qt.ItemDataRole.BackgroundRole and row.get("status") not in (None, "", MATCHED):
            return QColor("#fff2cc" if row.get("status") == PENDING else "#fde2d7")
        return None


class LedgerAnalysisDialog(QDialog):
    draftChanged = pyqtSignal(object)
    accountingRequested = pyqtSignal(object)
    refreshRequested = pyqtSignal()
    flowActionRequested = pyqtSignal(str, str)

    def __init__(self, draft, parent=None):
        super().__init__(parent)
        self.setWindowTitle(t("ledger.title"))
        self.draft = dict(draft)
        self.lines = tuple(PaymentLine(**line) for line in draft["lines"])
        self.previous = tuple(PaymentLine(**line) for line in draft.get("previous_lines", ()))
        self.groups = tuple(FlowGroup(**{**group, "amount": Decimal(group["amount"])})
                            for group in draft.get("groups", ()))
        self.decisions = dict(draft.get("decisions") or {})
        self.match_decisions = list(draft.get("match_decisions") or [])
        self._locating = False
        self.prior_links = dict(draft.get("prior_links") or {})
        outer = QVBoxLayout(self)
        self.phase = QLabel(t("ledger." + str(draft.get("phase") or "local")), self)
        self.summary = QLabel(self)
        self.summary.setWordWrap(True)
        outer.addWidget(self.phase)
        outer.addWidget(self.summary)
        self.currency_confirm = QCheckBox(t("ledger.confirm_usd"), self)
        self.currency_confirm.setChecked(draft.get("currency") == "USD" and draft.get("currency_confirmed") is True)
        self.currency_confirm.setEnabled(not draft.get("accounting_command"))
        self.currency_confirm.toggled.connect(lambda _: self._recalculate())
        outer.addWidget(self.currency_confirm)
        self.category_filter = QComboBox(self)
        self.category_filter.addItem(t("ledger.category.all"), "")
        for key in CATEGORIES:
            self.category_filter.addItem(t("ledger.category." + key), key)
        self.category_filter.currentIndexChanged.connect(self._filter_category)
        outer.addWidget(self.category_filter)
        splitter = QSplitter(self)
        self.left, self.right = QTableView(splitter), QTableView(splitter)
        self.left_model = LedgerTableModel(("source", "ledger_type", "payment_date", "flow_no",
                                           "payee", "raw_amount", "effective_amount", "cost", "comparison", "difference", "decision", "category",
                                           "category2", "bank_card", "other", "other2"), self)
        self.right_model = LedgerTableModel(("flow_no", "payee", "project", "raw_cost_code", "leaf_id", "flow_amount", "comparison"), self)
        for table, model in ((self.left, self.left_model), (self.right, self.right_model)):
            table.setModel(model)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            table.setAlternatingRowColors(True)
            table.horizontalHeader().setStretchLastSection(True)
        self.left.selectionModel().currentRowChanged.connect(self._selection_changed)
        self.right.clicked.connect(self._right_clicked)
        outer.addWidget(splitter, 1)
        flow_actions = QHBoxLayout()
        self.edit_flow = QPushButton(t("ledger.edit_flow"), self)
        self.delete_flow = QPushButton(t("ledger.delete_flow"), self)
        self.edit_flow.clicked.connect(lambda: self._flow_action("edit"))
        self.delete_flow.clicked.connect(lambda: self._flow_action("delete"))
        flow_actions.addWidget(self.edit_flow)
        flow_actions.addWidget(self.delete_flow)
        outer.addLayout(flow_actions)
        payment_actions = QHBoxLayout()
        self.payment_row = QComboBox(self)
        payment_actions.addWidget(self.payment_row, 1)
        for action in ("correct", "delete", "restore", "keep", "source"):
            button = QPushButton(t("ledger.payment_" + action), self)
            button.clicked.connect(lambda _checked=False, action=action: self._payment_action(action))
            setattr(self, "payment_" + action, button)
            payment_actions.addWidget(button)
        outer.addLayout(payment_actions)
        self.details = QLabel(self)
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.details)
        choices = QFormLayout()
        self.candidates = QComboBox(self)
        self.confirm_match = QPushButton(t("ledger.confirm_match"), self)
        self.confirm_match.clicked.connect(self._confirm_match)
        row = QHBoxLayout()
        row.addWidget(self.candidates, 1)
        row.addWidget(self.confirm_match)
        choices.addRow(t("ledger.candidate"), row)
        self.prior = QComboBox(self)
        confirm_prior = QPushButton(t("ledger.confirm_prior"), self)
        confirm_prior.clicked.connect(self._confirm_prior)
        row = QHBoxLayout()
        row.addWidget(self.prior, 1)
        row.addWidget(confirm_prior)
        choices.addRow(t("ledger.prior"), row)
        outer.addLayout(choices)
        self.decision_list = QComboBox(self)
        self.decision_list.activated.connect(lambda _: self._choose_saved_decision())
        outer.addWidget(self.decision_list)
        editor_box = QGroupBox(t("ledger.decision_title"), self)
        editor_box.setCheckable(True)
        editor_box.setChecked(False)
        editor_layout = QVBoxLayout(editor_box)
        self.decision_editor = LedgerDecisionEditor(self)
        editor_layout.addWidget(self.decision_editor)
        self.decision_editor.setVisible(False)
        editor_box.toggled.connect(self.decision_editor.setVisible)
        self.editor_box = editor_box
        outer.addWidget(editor_box)
        self.left.selectionModel().selectionChanged.connect(lambda *_: self._editor_selection())
        self.right.selectionModel().selectionChanged.connect(lambda *_: self._editor_leaves())
        buttons = QDialogButtonBox(self)
        unique = buttons.addButton(t("ledger.confirm_unique"), QDialogButtonBox.ButtonRole.ActionRole)
        unique.clicked.connect(self._confirm_unique_prior)
        self.next_button = buttons.addButton(t("ledger.next"), QDialogButtonBox.ButtonRole.ActionRole)
        self.next_button.clicked.connect(self._request_accounting)
        self.save_button = buttons.addButton(t("ledger.decision_save"), QDialogButtonBox.ButtonRole.ActionRole)
        self.save_button.clicked.connect(self._save_private_draft)
        refresh = buttons.addButton(t("ledger.decision_refresh"), QDialogButtonBox.ButtonRole.ActionRole)
        refresh.clicked.connect(self.refreshRequested.emit)
        self.export_button = buttons.addButton(t("ledger.export"), QDialogButtonBox.ButtonRole.ActionRole)
        self.export_button.clicked.connect(self._export)
        buttons.addButton(t("common.close"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self._recalculate()
        _bound(self, 1320, 740)

    def _editor_ready(self):
        if self.decision_editor.dirty and not self.draft.get("accounting_command"):
            QMessageBox.warning(self, t("ledger.title"), t("ledger.decision_unconfirmed"))
            return False
        return True

    def _save_private_draft(self):
        if self._editor_ready():
            self.draftChanged.emit(self.current_draft())

    def _flow_action(self, action):
        if self._pending_submission() or not self._editor_ready():
            return
        selected = self.right.selectionModel().selectedRows()
        if len(selected) != 1 or not self.draft.get("complete"):
            QMessageBox.information(self, t("ledger.title"), t("ledger.select_one_leaf"))
            return
        self.draftChanged.emit(self.current_draft())
        self.flowActionRequested.emit(self.right_model.rows[selected[0].row()]["leaf_id"], action)

    def _payment_action(self, action):
        if self._pending_submission() or not self._editor_ready():
            return
        from datetime import datetime
        from uuid import uuid4

        from costflow.services.financial_ledger_adjustments import EDITABLE, review_payments

        review = review_payments(self.current_draft())
        identity = self.payment_row.currentData()
        line = next((line for line in review.originals if line.line_id == identity), None)
        if line is None or review.merged.unresolved:
            QMessageBox.warning(self, t("ledger.title"), t("ledger.payment_identity_required"))
            return
        signature = review.conflicts.get(identity, {}).get("source_signature", line.content_signature())
        values = {}
        if action == "correct":
            keys = sorted(EDITABLE)
            labels = [t("ledger.field." + key) for key in keys]
            label, ok = QInputDialog.getItem(self, t("ledger.payment_correct"), t("ledger.export_key"), labels, 0, False)
            if not ok:
                return
            key = keys[labels.index(label)]
            effective = next((value for value in review.merged.effective if value.line_id == identity), line)
            value, ok = QInputDialog.getText(self, t("ledger.payment_correct"), label, text=getattr(effective, key))
            if not ok:
                return
            values[key] = value
        elif QMessageBox.question(self, t("ledger.payment_" + action), t("ledger.payment_change_confirm"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        change = {"change_id": uuid4().hex, "line_id": identity, "action": action, "values": values,
            "source_signature": signature, "edited_at": datetime.now(UTC).isoformat()}
        candidate = {**self.current_draft(), "payment_changes": [*self.draft.get("payment_changes", []), change]}
        try:
            review_payments(candidate)
        except (ValueError, TypeError) as error:
            QMessageBox.warning(self, t("ledger.title"), t(str(error)))
            return
        self.draft.update(payment_changes=candidate["payment_changes"], phase="local", payment_edit_protocol=1)
        if action == "delete":
            retired = [d for d in self.match_decisions if d["line_ids"] == [identity]]
            self.draft.setdefault("decision_history", []).extend(retired)
            self.match_decisions = [d for d in self.match_decisions if d not in retired]
        if action == "correct" and set(values) & {"raw_amount", "flow_no", "payee", "ledger_type"}:
            self.draft["complete"] = False
        self._recalculate()

    def _export(self):
        if not self._editor_ready():
            return
        from costflow.services.financial_ledger_export import export_ledger

        path, _ = QFileDialog.getSaveFileName(self, t("ledger.export"), "", "Excel (*.xlsx)")
        if not path:
            return
        try:
            export_ledger(self.current_draft(), path)
        except FileExistsError:
            QMessageBox.warning(self, t("ledger.export"), t("ledger.export_exists"))
        except Exception as error:
            from costflow.services.error_guard import safe_error_message

            QMessageBox.warning(self, t("ledger.export"), safe_error_message(
                "ledger.operation_failed", error, context="financial_ledger_export"))

    def _request_accounting(self):
        if self._editor_ready():
            self.accountingRequested.emit(self.current_draft())

    def current_draft(self):
        return {**self.draft, "decisions": dict(self.decisions), "match_decisions": list(self.match_decisions),
                "prior_links": dict(self.prior_links),
                "currency": "USD", "currency_confirmed": self.currency_confirm.isChecked()}

    def _recalculate(self, *, reject_invalid_mapping=False):
        merged = None
        try:
            from costflow.services.financial_ledger_adjustments import review_payments

            review = review_payments(self.current_draft())
            merged = review.merged
            effective = merged.effective if not merged.unresolved else self.lines
            effective_decisions = {self.prior_links.get(key, key) if self.prior_links.get(key) != "new" else key: value
                                   for key, value in self.decisions.items()}
            if self.draft.get("complete"):
                self.match_decisions = revalidate_decisions(self.current_draft())
            self.results = decision_comparisons(
                self.current_draft(), effective, self.groups,
                complete=bool(self.draft.get("complete")) and not merged.unresolved and not review.conflicts,
                legacy_decisions=effective_decisions, compare=compare_ledger,
            )
        except ValueError as error:
            if reject_invalid_mapping and merged is None:
                # A tentative mapping must roll back in its editor while the
                # previous valid tables remain available for correction.
                raise
            self.results, self.by_line, self.by_group, self._display_lines = (), {}, {}, ()
            self.left_model.replace_rows([])
            self.right_model.replace_rows([])
            self.next_button.setEnabled(False)
            self.summary.setText(t("ledger.capacity") if getattr(error, "code", "") == "ledger_capacity_exceeded"
                                 else t("ledger.comparison_failed") + "\n" + str(error))
            return
        self.by_line = {line_id: result for result in self.results for line_id in result.line_ids}
        self.by_leaf = {leaf_id: result for result in reversed(self.results) for leaf_id in result.leaf_ids}
        self.by_group = {group_id: result for result in self.results
                         for group_id in (*result.group_ids, *result.candidate_ids)}
        self._display_lines = effective
        selected_payment = self.payment_row.currentData()
        self.payment_row.clear()
        for original in review.originals:
            state = review.conflicts.get(original.line_id, {}).get("reason")
            label = f"{original.sheet}/{original.row_number} · {original.payee} · {original.raw_amount}"
            if state:
                label += " · " + t("ledger.payment_conflict_" + state)
            elif review.adjustments.get(original.line_id, {}).get("deleted"):
                label += " · " + t("ledger.payment_deleted")
            self.payment_row.addItem(label, original.line_id)
        if self.payment_row.findData(selected_payment) >= 0:
            self.payment_row.setCurrentIndex(self.payment_row.findData(selected_payment))
        originals_by_id = {line.line_id: line for line in review.originals}
        output = []
        for line in effective:
            result = self.by_line.get(line.line_id)
            status = result.status if result else PENDING
            text = t("ledger.category.user_excluded") if status == USER_EXCLUDED else comparison_text(result, language=current_language()) if result else t("ledger.authority_required")
            try:
                cost = f"{line.cost:,.2f}"
            except ValueError:
                cost = ""
            decision = next((d for d in self.match_decisions if line.line_id in d["line_ids"]), None)
            state = t("ledger.decision_" + ("review" if decision and decision.get("status") == "needs_review" else "confirmed" if decision else "automatic"))
            if not decision and line.line_id in effective_decisions:
                state = t("ledger.decision_legacy")
            tooltip = f"{line.sheet} / {line.row_number}\n{text}\n{state}"
            if result:
                reason_key = result.reason if (result.reason or "").startswith("ledger.") else "ledger.reason." + (result.reason or "")
                tooltip += "\n" + t("ledger.decision_reason") + ": " + (t(reason_key) if result.reason else text)
            if result and result.flow_amount is not None:
                tooltip += f"\n{t('ledger.field.cost')}: {result.ledger_amount:,.2f}; {t('ledger.field.flow_amount')}: {result.flow_amount:,.2f}; {t('ledger.field.difference')}: {result.difference:,.2f}"
            output.append({**asdict(line), "raw_amount": originals_by_id[line.line_id].raw_amount,
                           "effective_amount": line.raw_amount, "source": f"{line.sheet} / {line.row_number}", "cost": cost,
                           "comparison": t("ledger.category." + category(status)) + " · " + text, "status": status, "tooltip": tooltip,
                           "difference": str(result.difference) if result and result.difference is not None else "", "decision": state,
                           "bank_card": ("•••• " + line.bank_card[-4:]) if line.bank_card else ""})
        self.left_model.replace_rows(output)
        candidate_rows = {r["row_id"]: r for r in self.draft.get("candidate_rows", [])}
        right_rows = []
        for group in self.groups:
            for leaf_id in group.leaf_ids:
                result = self.by_leaf.get(leaf_id) or self.by_group.get(group.group_id)
                status = result.status if result else ""
                right_rows.append({"flow_no": group.flow_no, "payee": group.payee,
                    "project": group.project_name or group.project_id, "leaf_id": leaf_id, "group_id": group.group_id,
                    "raw_cost_code": candidate_rows.get(leaf_id, {}).get("recognized_cost_code", ""),
                    "flow_amount": str(candidate_rows[leaf_id]["split_amount"]) if leaf_id in candidate_rows else str(group.amount),
                    "comparison": t("ledger.category." + category(status)) if status else "",
                    "status": status, "tooltip": (group.project_name or group.project_id) + "\n" + leaf_id})
        self.right_model.replace_rows(right_rows)
        self.decision_list.clear()
        self.decision_list.addItem(t("ledger.decision_history") + f" ({len(self.draft.get('decision_history', []))})", "")
        for decision in self.match_decisions:
            self.decision_list.addItem(
                ", ".join(decision["line_ids"]) + " · " + t("ledger.decision_" + (
                    "review" if decision.get("status") != "confirmed" else "confirmed")), decision["decision_id"])
        for number, decision in enumerate(self.draft.get("decision_history", [])):
            self.decision_list.addItem(t("ledger.decision_history") + f" #{number + 1} · " + decision.get("action", ""),
                                       f"history:{number}")
        counts = Counter(result.status for result in self.results)
        text = t("ledger.summary").format(lines=len(effective), new=sum(counts[key] for key in NEW_COST_STATUSES),
                                          different=counts[MISMATCH], pending=counts[PENDING])
        text += "\n" + " · ".join(t("ledger.category." + key) + ": " + str(sum(count for status, count in counts.items() if category(status) == key)) for key in CATEGORIES)
        if merged.unresolved:
            text += "\n" + t("ledger.prior_pending").format(count=len(merged.unresolved))
        if review.conflicts:
            text += "\n" + t("ledger.payment_conflicts").format(count=len(review.conflicts))
        if not self.draft.get("complete"):
            text += "\n" + t("ledger.scope_incomplete")
        if accounting_unavailable(self.current_draft()):
            text += "\n" + t("ledger.decision_accounting_unavailable")
        self.summary.setText(text)
        self.next_button.setEnabled(self.currency_confirm.isChecked() and not merged.unresolved
            and not review.conflicts
            and not any(line.issues for line in effective)
            and not accounting_unavailable(self.current_draft())
            and (not self.draft.get("candidate_revision") or bool(self.draft.get("complete"))
                 or bool(self.draft.get("accounting_command"))))
        self.export_button.setEnabled(bool(self.draft.get("complete")) and not self.draft.get("accounting_command"))
        self.editor_box.setEnabled(not self.draft.get("accounting_command"))
        self._filter_category()
        self.draftChanged.emit(self.current_draft())

    def _selected_line(self):
        index = self.left.currentIndex()
        return self._display_lines[index.row()] if index.isValid() else None

    def _selection_changed(self, current, _previous):
        if self._locating:
            return
        self.candidates.clear()
        self.prior.clear()
        if not current.isValid():
            return
        line = self._display_lines[current.row()]
        self.details.setText(self.left_model.rows[current.row()]["tooltip"])
        result = self.by_line.get(line.line_id)
        decision = next((d for d in self.match_decisions if line.line_id in d["line_ids"]), None)
        if decision:
            self.select_decision(decision["decision_id"])
            return
        selected_groups = (*result.group_ids, *result.candidate_ids) if result else ()
        self.right.selectionModel().clearSelection()
        first_right = None
        for index, row in enumerate(self.right_model.rows):
            if (row["leaf_id"] in result.leaf_ids if result and result.leaf_ids else row["group_id"] in selected_groups):
                model_index = self.right_model.index(index, 0)
                self.right.selectionModel().select(
                    model_index, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                )
                if first_right is None:
                    first_right = model_index
        if first_right is not None:
            self.right.scrollTo(first_right)
        self.candidates.addItem(t("ledger.choose_candidate"), "")
        if result:
            candidate_ids = result.candidate_ids or result.group_ids if result else ()
            for group in self.groups:
                if group.group_id in candidate_ids:
                    self.candidates.addItem(
                        f"{group.project_name} · {group.payee} · {group.amount:,.2f} · {', '.join(group.record_keys)}",
                        group.group_id,
                    )
            self.candidates.addItem(t("ledger.no_match"), "no_match")
        self.confirm_match.setText(t("ledger.legacy_confirm") if line.is_ramp and not self.match_decisions else t("ledger.confirm_match"))
        self.candidates.setEnabled(bool(self.draft.get("candidate_proof_version")))
        self.confirm_match.setEnabled(bool(self.draft.get("candidate_proof_version")))
        self.prior.addItem(t("ledger.choose_candidate"), "")
        self.prior.addItem(t("ledger.new_payment"), "new")
        for old in self.previous:
            self.prior.addItem(f"{old.sheet}/{old.row_number} · {old.payment_date} · {old.payee} · {old.raw_amount}", old.line_id)

    def _confirm_match(self):
        if self._pending_submission() or not self._editor_ready():
            return
        if not self.draft.get("complete"):
            QMessageBox.warning(self, t("ledger.title"), t("ledger.decision_wait"))
            return
        selected = self.candidates.currentData()
        line = self._selected_line()
        if (selected and line and line.is_ramp and not self.match_decisions
                and len(self.decision_editor.selected_lines()) == 1):
            if selected != "no_match":
                group = next((g for g in self.groups if g.group_id == selected), None)
                if group is None:
                    return
                aliases = self.draft.get("aliases")
                left = recipient_key(line.payee, line.vendor_id, aliases)
                right = recipient_key(group.payee, group.vendor_id, aliases)
                if left.startswith("vendor:") and right.startswith("vendor:") and left != right:
                    QMessageBox.warning(self, t("ledger.title"), t("ledger.decision_recipient_confirmation"))
                    return
            incoming_id = next((key for key, value in self.prior_links.items() if value == line.line_id), line.line_id)
            self.decisions[incoming_id] = selected
            self._recalculate()
            return
        if selected == "no_match":
            self.decision_editor.basis.setCurrentIndex(self.decision_editor.basis.findData("ledger"))
            self.decision_editor.apply("no_match")
        elif selected:
            self.right.selectionModel().clearSelection()
            for index, row in enumerate(self.right_model.rows):
                if row["group_id"] == selected:
                    self.right.selectionModel().select(self.right_model.index(index, 0),
                        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
            self.editor_box.setChecked(True)
            self.decision_editor.apply("confirm")

    def _filter_category(self):
        if not hasattr(self, "left_model"):
            return
        selected = self.category_filter.currentData()
        self.left.selectionModel().clearSelection()
        self.right.selectionModel().clearSelection()
        for table, model in ((self.left, self.left_model), (self.right, self.right_model)):
            for index, row in enumerate(model.rows):
                table.setRowHidden(index, bool(selected and category(row.get("status")) != selected))

    def _editor_selection(self):
        if not self._locating:
            self.decision_editor.load_selection()

    def _editor_leaves(self):
        if not self._locating:
            self.decision_editor.load_leaves()

    def _choose_saved_decision(self):
        identity = self.decision_list.currentData()
        if identity and identity.startswith("history:"):
            decision = self.draft["decision_history"][int(identity.split(":")[1])]
            QMessageBox.information(self, t("ledger.decision_history"), self._decision_detail(decision))
        else:
            self.select_decision(identity)

    @staticmethod
    def _decision_detail(decision):
        action = t("ledger.decision_" + decision.get("action", "confirm"))
        basis = t("ledger.decision_" + decision.get("cost_basis", "ledger"))
        return (f"{action} · {basis} · {decision.get('cost_amount', '')}\n"
                + ", ".join(decision.get("line_ids", [])) + "\n"
                + ", ".join(decision.get("leaf_ids", [])) + "\n"
                + "\n".join(str(a["leaf_id"]) + ": " + str(a["amount"]) for a in decision.get("allocations", []))
                + "\n" + t(decision.get("review_reason") or "ledger.decision_private"))

    def select_decision(self, identity):
        decision = next((d for d in self.match_decisions if d["decision_id"] == identity), None)
        if not decision:
            return
        self.category_filter.setCurrentIndex(0)
        self._locating = True
        try:
            for table, model, field, ids in ((self.left, self.left_model, "line_id", decision["line_ids"]),
                    (self.right, self.right_model, "leaf_id", decision.get("leaf_ids", []))):
                table.selectionModel().clearSelection()
                for index, row in enumerate(model.rows):
                    if row[field] in ids:
                        table.selectionModel().select(model.index(index, 0),
                            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
                        table.scrollTo(model.index(index, 0))
        finally:
            self._locating = False
        self.editor_box.setChecked(True)
        self.decision_editor.load_selection()
        self.details.setText(self._decision_detail(decision))

    def _right_clicked(self, index):
        if self._locating:
            return
        row = self.right_model.rows[index.row()]
        result = self.by_leaf.get(row["leaf_id"]) or self.by_group.get(row["group_id"])
        if not result or not result.line_ids:
            self.details.setText(row["tooltip"] + "\n" + t("ledger.category." + category(result.status) if result else "ledger.category.payment_not_found")
                + (f"\n{t('ledger.field.cost')}: {result.ledger_amount}; {t('ledger.field.flow_amount')}: {result.flow_amount}; {t('ledger.field.difference')}: {result.difference}" if result else ""))
            return
        self._locating = True
        try:
            self.left.selectionModel().clearSelection()
            for number, line in enumerate(self._display_lines):
                if line.line_id in result.line_ids:
                    self.left.selectionModel().select(self.left_model.index(number, 0),
                        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
                    self.left.scrollTo(self.left_model.index(number, 0))
                    self.details.setText(self.left_model.rows[number]["tooltip"])
        finally:
            self._locating = False
        self.decision_editor.load_selection()

    def _confirm_prior(self):
        if self._pending_submission():
            return
        line = self._selected_line()
        selected = self.prior.currentData()
        incoming_id = next((key for key, value in self.prior_links.items() if line is not None and value == line.line_id),
                           line.line_id if line is not None else "")
        if line is not None and selected and incoming_id in {item.line_id for item in self.lines}:
            previous = self.prior_links.get(incoming_id)
            self.prior_links[incoming_id] = selected
            try:
                self._recalculate(reject_invalid_mapping=True)
            except ValueError as error:
                if previous is None:
                    self.prior_links.pop(incoming_id, None)
                else:
                    self.prior_links[incoming_id] = previous
                QMessageBox.warning(self, t("ledger.title"), str(error))

    def _confirm_unique_prior(self):
        if self._pending_submission():
            return
        try:
            candidates = prior_line_candidates(self.lines, self.previous)
        except ValueError as error:
            QMessageBox.warning(self, t("ledger.title"), t("ledger.comparison_failed") + "\n" + str(error))
            return
        prior = {line.line_id: line for line in self.previous}
        uses = Counter(candidate for values in candidates.values() for candidate in values)
        for line in self.lines:
            values = candidates[line.line_id]
            if (len(values) == 1 and uses[values[0]] == 1
                    and prior[values[0]].content_signature() == line.content_signature()):
                self.prior_links[line.line_id] = values[0]
        self._recalculate()

    def _pending_submission(self):
        if not self.draft.get("accounting_command"):
            return False
        QMessageBox.information(self, t("ledger.title"), t("ledger.retry_pending"))
        return True
