"""Editable cloud-authoritative payment details for one off-process expense."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QMessageBox,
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
        on_save: Callable[[Mapping[str, object]], None],
        on_delete: Callable[[Mapping[str, object]], None],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._on_save = on_save
        self._on_delete = on_delete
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
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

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
            item = QTableWidgetItem(str(value or ""))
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
            str(payload.get(field) or "").strip()
            != str(original.get(field) or "").strip()
            for field in fields
        )

    def _save_rows(self) -> None:
        try:
            for row in range(self.table.rowCount()):
                payload = self._row_payload(row)
                original = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
                if self._changed(payload, original):
                    self._on_save(payload)
            self.accept()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, t("dlg.off_process_payment.title"), _ui_error_message('error.operation_failed.message', exc, context='off_process_payment_dialog._save_rows'))

    def _delete_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        try:
            payload = self._row_payload(row)
            if payload.get("payment_id"):
                self._on_delete(payload)
            self.table.removeRow(row)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, t("dlg.off_process_payment.title"), _ui_error_message('error.operation_failed.message', exc, context='off_process_payment_dialog._delete_selected'))
