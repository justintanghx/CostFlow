"""Admin dialog for staged business-api compute job inventory."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from costflow.services.business_api_client import (
    BusinessApiError,
    build_business_api_client_from_cloud,
)
from costflow.services.i18n import t


class CloudJobsDialog(QDialog):
    COLS = ("Created", "Type", "Status", "Source", "Batch", "Rows", "Scopes", "Diagnostics")

    def __init__(self, db, cloud=None, *, client=None, parent=None) -> None:
        super().__init__(parent)
        self._db = db
        self._cloud = cloud
        self._client = client
        self._rows: list[dict[str, Any]] = []
        self.setMinimumSize(920, 560)
        self._build_ui()
        self._retranslate()
        self._timer = QTimer(self)
        self._timer.setInterval(10000)
        self._timer.timeout.connect(self.refresh)
        self.refresh()
        self._timer.start()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)

        self._hint = QLabel(self)
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet("color:#5f6368;")
        outer.addWidget(self._hint)

        filters = QHBoxLayout()
        self._source_key_label = QLabel(self)
        filters.addWidget(self._source_key_label)
        self.input_source_key = QLineEdit(self)
        self.input_source_key.setPlaceholderText("scope.dynamic_cost")
        self.input_source_key.returnPressed.connect(self.refresh)
        filters.addWidget(self.input_source_key, 1)

        self._source_batch_label = QLabel(self)
        filters.addWidget(self._source_batch_label)
        self.input_source_batch_id = QLineEdit(self)
        self.input_source_batch_id.returnPressed.connect(self.refresh)
        filters.addWidget(self.input_source_batch_id, 1)
        outer.addLayout(filters)

        bar = QHBoxLayout()
        self.btn_refresh = QPushButton(self)
        self.btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(self.btn_refresh)
        bar.addStretch(1)
        self.lbl_status = QLabel("", self)
        self.lbl_status.setStyleSheet("color:#5f6368;")
        bar.addWidget(self.lbl_status)
        outer.addLayout(bar)

        self.table = QTableWidget(0, len(self.COLS), self)
        self.table.setHorizontalHeaderLabels(list(self.COLS))
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self._load_selected_detail)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        outer.addWidget(self.table, 3)

        self.detail = QPlainTextEdit(self)
        self.detail.setReadOnly(True)
        outer.addWidget(self.detail, 2)

    def _retranslate(self) -> None:
        self.setWindowTitle(t("dlg.cloud_jobs.title"))
        self._hint.setText(t("dlg.cloud_jobs.hint"))
        self._source_key_label.setText(t("dlg.cloud_jobs.source_key"))
        self._source_batch_label.setText(t("dlg.cloud_jobs.source_batch_id"))
        self.input_source_batch_id.setPlaceholderText(t("dlg.cloud_jobs.source_batch_ph"))
        self.btn_refresh.setText(t("dlg.cloud_jobs.refresh"))
        self.detail.setPlaceholderText(t("dlg.cloud_jobs.detail_placeholder"))

    def closeEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().closeEvent(event)

    def refresh(self) -> None:
        selected_job_id = self._selected_job_id()
        try:
            payload = self._api_client().list_jobs(
                limit=100,
                offset=0,
                source_key=self.input_source_key.text().strip(),
                source_batch_id=self.input_source_batch_id.text().strip(),
            )
            items = payload.get("items")
            self._rows = [dict(item) for item in items if isinstance(item, Mapping)]
            self._populate_table(selected_job_id=selected_job_id)
            self._set_status()
            if not self._rows:
                self.detail.setPlainText(t("dlg.cloud_jobs.empty"))
                return
            if selected_job_id:
                for idx, row in enumerate(self._rows):
                    if str(row.get("job_id") or "") == selected_job_id:
                        self.table.selectRow(idx)
                        self._load_selected_detail()
                        return
            self.table.selectRow(0)
            self._load_selected_detail()
        except BusinessApiError as exc:
            self._rows = []
            self.table.setRowCount(0)
            self.detail.setPlainText(str(exc))
            self.lbl_status.setText(t("dlg.cloud_jobs.load_failed").format(error=exc))
        except Exception as exc:  # noqa: BLE001
            self._rows = []
            self.table.setRowCount(0)
            self.detail.setPlainText(str(exc))
            self.lbl_status.setText(t("dlg.cloud_jobs.load_failed").format(error=exc))

    def _populate_table(self, *, selected_job_id: str = "") -> None:
        del selected_job_id
        self.table.setRowCount(len(self._rows))
        for row_index, row in enumerate(self._rows):
            rows_imported = max(0, int(row.get("rows_imported") or 0))
            cells = (
                str(row.get("created_at") or ""),
                str(row.get("job_type") or ""),
                str(row.get("status") or ""),
                str(row.get("source_key") or ""),
                str(row.get("source_batch_id") or ""),
                str(rows_imported) if rows_imported else "",
                ", ".join(str(item) for item in (row.get("cache_scopes") or []) if str(item)),
                str(row.get("diagnostics_id") or ""),
            )
            for col_index, text in enumerate(cells):
                self.table.setItem(row_index, col_index, QTableWidgetItem(text))

    def _set_status(self) -> None:
        counts = {"queued": 0, "running": 0, "failed": 0, "done": 0}
        for row in self._rows:
            status = str(row.get("status") or "")
            if status in counts:
                counts[status] += 1
        total = len(self._rows)
        filters: list[str] = []
        source_key = self.input_source_key.text().strip()
        source_batch_id = self.input_source_batch_id.text().strip()
        if source_key:
            filters.append(f"source={source_key}")
        if source_batch_id:
            filters.append(f"batch={source_batch_id}")
        filter_text = f" | {'; '.join(filters)}" if filters else ""
        self.lbl_status.setText(
            t("dlg.cloud_jobs.status").format(
                total=total,
                queued=counts["queued"],
                running=counts["running"],
                failed=counts["failed"],
                done=counts["done"],
                filters=filter_text,
            )
        )

    def _selected_job_id(self) -> str:
        selected = self.table.selectionModel().selectedRows()
        if not selected:
            return ""
        row = selected[0].row()
        if row < 0 or row >= len(self._rows):
            return ""
        return str(self._rows[row].get("job_id") or "")

    def _load_selected_detail(self) -> None:
        job_id = self._selected_job_id()
        if not job_id:
            self.detail.clear()
            return
        try:
            payload = self._api_client().read_job(job_id)
            self.detail.setPlainText(json.dumps(payload, ensure_ascii=False, indent=2))
        except BusinessApiError as exc:
            self.detail.setPlainText(str(exc))
        except Exception as exc:  # noqa: BLE001
            self.detail.setPlainText(str(exc))

    def _api_client(self):
        if self._client is None:
            self._client = build_business_api_client_from_cloud(self._db, self._cloud)
        return self._client


__all__ = ["CloudJobsDialog"]
