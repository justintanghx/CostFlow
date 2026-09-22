"""Bounded local ledger mapping and recipient-level comparison workbench."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict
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
    QFormLayout,
    QHBoxLayout,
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
    merge_ledger_lines,
    prior_line_candidates,
)
from costflow.services.financial_ledger_import import (
    LEDGER_FIELDS,
    OPTIONAL_CODE_FIELD,
    SheetMapping,
)
from costflow.services.i18n import current_language, t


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

    def __init__(self, draft, parent=None):
        super().__init__(parent)
        self.setWindowTitle(t("ledger.title"))
        self.draft = dict(draft)
        self.lines = tuple(PaymentLine(**line) for line in draft["lines"])
        self.previous = tuple(PaymentLine(**line) for line in draft.get("previous_lines", ()))
        self.groups = tuple(FlowGroup(**{**group, "amount": Decimal(group["amount"])})
                            for group in draft.get("groups", ()))
        self.decisions = dict(draft.get("decisions") or {})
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
        splitter = QSplitter(self)
        self.left, self.right = QTableView(splitter), QTableView(splitter)
        self.left_model = LedgerTableModel(("source", "ledger_type", "payment_date", "flow_no",
                                           "payee", "raw_amount", "cost", "comparison", "category",
                                           "category2", "bank_card", "other", "other2"), self)
        self.right_model = LedgerTableModel(("flow_no", "payee", "flow_amount", "comparison"), self)
        for table, model in ((self.left, self.left_model), (self.right, self.right_model)):
            table.setModel(model)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            table.setAlternatingRowColors(True)
            table.horizontalHeader().setStretchLastSection(True)
        self.left.selectionModel().currentRowChanged.connect(self._selection_changed)
        outer.addWidget(splitter, 1)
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
        buttons = QDialogButtonBox(self)
        unique = buttons.addButton(t("ledger.confirm_unique"), QDialogButtonBox.ButtonRole.ActionRole)
        unique.clicked.connect(self._confirm_unique_prior)
        self.next_button = buttons.addButton(t("ledger.next"), QDialogButtonBox.ButtonRole.ActionRole)
        self.next_button.clicked.connect(lambda: self.accountingRequested.emit(self.current_draft()))
        buttons.addButton(t("common.close"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self._recalculate()
        _bound(self, 1320, 740)

    def current_draft(self):
        return {**self.draft, "decisions": dict(self.decisions), "prior_links": dict(self.prior_links),
                "currency": "USD", "currency_confirmed": self.currency_confirm.isChecked()}

    def _recalculate(self, *, reject_invalid_mapping=False):
        merged = None
        try:
            merged = merge_ledger_lines(self.lines, self.previous, mode=self.draft["mode"], links=self.prior_links)
            effective = merged.effective if not merged.unresolved else self.lines
            effective_decisions = {self.prior_links.get(key, key) if self.prior_links.get(key) != "new" else key: value
                                   for key, value in self.decisions.items()}
            self.results = compare_ledger(
                effective, self.groups, project_id=self.draft["project_id"],
                complete=bool(self.draft.get("complete")) and not merged.unresolved,
                aliases=self.draft.get("aliases"), decisions=effective_decisions,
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
        self.by_group = {group_id: result for result in self.results
                         for group_id in (*result.group_ids, *result.candidate_ids)}
        self._display_lines = effective
        output = []
        for line in effective:
            result = self.by_line.get(line.line_id)
            status = result.status if result else PENDING
            text = comparison_text(result, language=current_language()) if result else t("ledger.authority_required")
            try:
                cost = f"{line.cost:,.2f}"
            except ValueError:
                cost = ""
            tooltip = f"{line.sheet} / {line.row_number}\n{text}"
            if result and result.flow_amount is not None:
                tooltip += f"\n{t('ledger.field.cost')}: {result.ledger_amount:,.2f}; {t('ledger.field.flow_amount')}: {result.flow_amount:,.2f}"
            output.append({**asdict(line), "source": f"{line.sheet} / {line.row_number}", "cost": cost,
                           "comparison": text, "status": status, "tooltip": tooltip,
                           "bank_card": ("•••• " + line.bank_card[-4:]) if line.bank_card else ""})
        self.left_model.replace_rows(output)
        self.right_model.replace_rows([
            {"flow_no": group.flow_no, "payee": group.payee, "flow_amount": f"{group.amount:,.2f}",
             "comparison": comparison_text(self.by_group[group.group_id], language=current_language())
             if group.group_id in self.by_group else "",
             "status": self.by_group[group.group_id].status if group.group_id in self.by_group else "",
             "tooltip": group.project_name}
            for group in self.groups if group.project_id == self.draft["project_id"]
        ])
        counts = Counter(result.status for result in self.results)
        text = t("ledger.summary").format(lines=len(effective), new=sum(counts[key] for key in NEW_COST_STATUSES),
                                          different=counts[MISMATCH], pending=counts[PENDING])
        if merged.unresolved:
            text += "\n" + t("ledger.prior_pending").format(count=len(merged.unresolved))
        if not self.draft.get("complete"):
            text += "\n" + t("ledger.scope_incomplete")
        self.summary.setText(text)
        self.next_button.setEnabled(self.currency_confirm.isChecked() and not merged.unresolved
            and not any(line.issues for line in effective)
            and (not self.draft.get("candidate_revision") or bool(self.draft.get("complete"))
                 or bool(self.draft.get("accounting_command"))))
        self.draftChanged.emit(self.current_draft())

    def _selected_line(self):
        index = self.left.currentIndex()
        return self._display_lines[index.row()] if index.isValid() else None

    def _selection_changed(self, current, _previous):
        self.candidates.clear()
        self.prior.clear()
        if not current.isValid():
            return
        line = self._display_lines[current.row()]
        self.details.setText(self.left_model.rows[current.row()]["tooltip"])
        result = self.by_line.get(line.line_id)
        selected_groups = (*result.group_ids, *result.candidate_ids) if result else ()
        self.right.selectionModel().clearSelection()
        first_right = None
        for index, group in enumerate(group for group in self.groups if group.project_id == self.draft["project_id"]):
            if group.group_id in selected_groups:
                model_index = self.right_model.index(index, 0)
                self.right.selectionModel().select(
                    model_index, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                )
                if first_right is None:
                    first_right = model_index
        if first_right is not None:
            self.right.scrollTo(first_right)
        self.candidates.addItem(t("ledger.choose_candidate"), "")
        if line.is_ramp:
            candidate_ids = result.candidate_ids or result.group_ids if result else ()
            for group in self.groups:
                if group.group_id in candidate_ids:
                    self.candidates.addItem(
                        f"{group.project_name} · {group.payee} · {group.amount:,.2f} · {', '.join(group.record_keys)}",
                        group.group_id,
                    )
            self.candidates.addItem(t("ledger.no_match"), "no_match")
        self.candidates.setEnabled(line.is_ramp)
        self.confirm_match.setEnabled(line.is_ramp)
        self.prior.addItem(t("ledger.choose_candidate"), "")
        self.prior.addItem(t("ledger.new_payment"), "new")
        for old in self.previous:
            self.prior.addItem(f"{old.sheet}/{old.row_number} · {old.payment_date} · {old.payee} · {old.raw_amount}", old.line_id)

    def _confirm_match(self):
        if self._pending_submission():
            return
        line = self._selected_line()
        selected = self.candidates.currentData()
        if line is not None and line.is_ramp and selected:
            incoming_id = next((key for key, value in self.prior_links.items() if value == line.line_id), line.line_id)
            self.decisions[incoming_id] = selected
            self._recalculate()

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
