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


class CloudJobsDialog(QDialog):
    COLS = ["Created", "Type", "Status", "Source", "Batch", "Rows", "Scopes", "Diagnostics"]

    def __init__(self, db, cloud=None, *, client=None, parent=None) -> None:
        super().__init__(parent)
        self._db = db
        self._cloud = cloud
        self._client = client
        self._rows: list[dict[str, Any]] = []
        self.setWindowTitle("浜戠浠诲姟")
        self.setMinimumSize(920, 560)
        self._build_ui()
        self._timer = QTimer(self)
        self._timer.setInterval(10000)
        self._timer.timeout.connect(self.refresh)
        self.refresh()
        self._timer.start()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        hint = QLabel(
            "杩欓噷鏄剧ず business_api 宸叉寔涔呭寲鐨勫悗鍙颁换鍔°€傚綋鍓嶉樁娈典粎绠＄悊鍛樺彲瑙侊紝"
            "鐢ㄤ簬瑙傚療鎺掗槦銆佽繍琛屻€佸け璐ヤ笌璇婃柇 ID銆?",
            self,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#5f6368;")
        outer.addWidget(hint)

        filters = QHBoxLayout()
        filters.addWidget(QLabel("Source key", self))
        self.input_source_key = QLineEdit(self)
        self.input_source_key.setPlaceholderText("scope.dynamic_cost")
        self.input_source_key.returnPressed.connect(self.refresh)
        filters.addWidget(self.input_source_key, 1)
        filters.addWidget(QLabel("Batch id", self))
        self.input_source_batch_id = QLineEdit(self)
        self.input_source_batch_id.setPlaceholderText("optional source batch id")
        self.input_source_batch_id.returnPressed.connect(self.refresh)
        filters.addWidget(self.input_source_batch_id, 1)
        outer.addLayout(filters)

        bar = QHBoxLayout()
        self.btn_refresh = QPushButton("鍒锋柊", self)
        self.btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(self.btn_refresh)
        bar.addStretch(1)
        self.lbl_status = QLabel("", self)
        self.lbl_status.setStyleSheet("color:#5f6368;")
        bar.addWidget(self.lbl_status)
        outer.addLayout(bar)

        self.table = QTableWidget(0, len(self.COLS), self)
        self.table.setHorizontalHeaderLabels(self.COLS)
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
        self.detail.setPlaceholderText("閫夋嫨涓€鏉′换鍔℃煡鐪嬭鎯呫€?")
        outer.addWidget(self.detail, 2)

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
                self.detail.setPlainText("褰撳墠娌℃湁浜戠浠诲姟銆?")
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
            self.lbl_status.setText(f"璇诲彇澶辫触: {exc}")
        except Exception as exc:  # noqa: BLE001
            self._rows = []
            self.table.setRowCount(0)
            self.detail.setPlainText(str(exc))
            self.lbl_status.setText(f"璇诲彇澶辫触: {exc}")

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
            f"鍏?{total} 鏉?| queued {counts['queued']} | running {counts['running']} | "
            f"failed {counts['failed']} | done {counts['done']}{filter_text}"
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
