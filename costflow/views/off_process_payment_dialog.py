"""Editable cloud-authoritative payment details for one off-process expense."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.i18n import t


class OffProcessPaymentDialog(QDialog):
    def __init__(
        self,
        payments: Sequence[Mapping[str, object]],
        *,
        on_save: Callable[[Sequence[Mapping[str, object]]], bool],
        on_delete: Callable[[Mapping[str, object]], bool],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._on_save = on_save
        self._on_delete = on_delete
        self._pending: tuple[str, int] | None = None
        self._closed = False
        self._conflicted = False
        self.setWindowTitle(t("dlg.off_process_payment.title"))
        self.resize(760, 380)
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 4, self)
        self.table.setHorizontalHeaderLabels(
            [
                t("dlg.off_process_payment.date"),
                t("dlg.off_process_payment.payee"),
                t("dlg.off_process_payment.amount"),
                t("dlg.off_process_payment.link"),
            ]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(self.table)
        for payment in payments:
            self._append_row(payment)

        actions = QHBoxLayout()
        self.add_button = QPushButton(t("dlg.off_process_payment.add"), self)
        self.save_button = QPushButton(t("dlg.off_process_payment.save"), self)
        self.delete_button = QPushButton(t("dlg.off_process_payment.delete"), self)
        self.add_button.clicked.connect(lambda: self._append_row({}))
        self.save_button.clicked.connect(self._save_rows)
        self.delete_button.clicked.connect(self._delete_selected)
        actions.addWidget(self.add_button)
        actions.addWidget(self.save_button)
        actions.addWidget(self.delete_button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def locate_payment(self, payment_id: str) -> bool:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if str((item.data(Qt.ItemDataRole.UserRole) or {}).get("payment_id")) == payment_id:
                self.table.setCurrentCell(row, 0)
                self.table.selectRow(row)
                self.table.scrollToItem(item)
                self.table.setFocus()
                return True
        return False

    def _append_row(self, payment: Mapping[str, object]) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        values = (
            payment.get("paid_at"),
            payment.get("payee"),
            payment.get("amount"),
            payment.get("source_link"),
        )
        for column, value in enumerate(values):
            item = QTableWidgetItem("" if value is None else str(value))
            self.table.setItem(row, column, item)
        self.table.item(row, 0).setData(Qt.ItemDataRole.UserRole, dict(payment))

    def _row_payload(self, row: int) -> dict[str, object]:
        original = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
        return {
            **dict(original),
            "paid_at": self.table.item(row, 0).text().strip(),
            "payee": self.table.item(row, 1).text().strip(),
            "amount": self.table.item(row, 2).text().strip(),
            "source_link": self.table.item(row, 3).text().strip(),
        }

    @staticmethod
    def _changed(
        payload: Mapping[str, object], original: Mapping[str, object]
    ) -> bool:
        fields = ("paid_at", "payee", "amount", "source_link")
        if not payload.get("payment_id"):
            return any(str(payload.get(field) or "").strip() for field in fields)
        return any(
            str(payload.get(field, "") if payload.get(field) is not None else "").strip()
            != str(original.get(field, "") if original.get(field) is not None else "").strip()
            for field in fields
        )

    def _save_rows(self) -> None:
        if self._pending is not None or self._conflicted:
            return
        try:
            changed = []
            for row in range(self.table.rowCount()):
                payload = self._row_payload(row)
                original = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
                if self._changed(payload, original):
                    changed.append(payload)
            if not changed:
                self.accept()
                return
            self._begin_submission("save")
            if not self._on_save(changed):
                self.mutation_state_changed("failed", t("dlg.off_process_payment.not_submitted"))
        except Exception as exc:  # noqa: BLE001
            self.mutation_state_changed("failed", _ui_error_message('error.operation_failed.message', exc, context='off_process_payment_dialog._save_rows'))

    def _delete_selected(self) -> None:
        if self._pending is not None or self._conflicted:
            return
        row = self.table.currentRow()
        if row < 0:
            return
        try:
            payload = self._row_payload(row)
            if payload.get("payment_id"):
                self._begin_submission("delete", row)
                if not self._on_delete(payload):
                    self.mutation_state_changed("failed", t("dlg.off_process_payment.not_submitted"))
            else:
                self.table.removeRow(row)
        except Exception as exc:  # noqa: BLE001
            self.mutation_state_changed("failed", _ui_error_message('error.operation_failed.message', exc, context='off_process_payment_dialog._delete_selected'))

    def _begin_submission(self, operation: str, row: int = -1) -> None:
        self._pending = (operation, row)
        self._set_editable(False)
        self.status.setText(t("dlg.off_process_payment.saving"))

    def _set_editable(self, enabled: bool) -> None:
        for widget in (self.table, self.add_button, self.save_button, self.delete_button):
            widget.setEnabled(enabled)

    def mutation_state_changed(self, state: str, message: str = "") -> None:
        if self._closed:
            return
        if state in {"pending", "waiting", "resolved_elsewhere"}:
            self.status.setText(t("dlg.off_process_payment." + state))
            return
        pending, self._pending = self._pending, None
        self._set_editable(True)
        if state == "conflict":
            self._conflicted = True
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            for button in (self.add_button, self.save_button, self.delete_button):
                button.setEnabled(False)
        if state == "completed" and pending:
            if pending[0] == "save":
                self.accept()
            else:
                self.table.removeRow(pending[1])
                self.status.setText(t("dlg.off_process_payment.deleted"))
        else:
            self.status.setText(message or t("dlg.off_process_payment.not_submitted"))

    def done(self, result: int) -> None:
        # Closing an in-flight dialog does not cancel or resubmit its cloud edit.
        self._closed = True
        super().done(result)
