"""Retired local-data rescue dialog retained for migration/test tooling only."""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..services.i18n import t
from ..services.local_rescue_service import LocalRescueService


class LocalRescueDialog(QDialog):
    """Legacy UI for migration/test rescue requests; not shipping-reachable."""

    PROJECT_COL_KEYS = [
        "dlg.local_rescue.project_col.id",
        "dlg.local_rescue.project_col.project",
        "dlg.local_rescue.project_col.profile",
        "dlg.local_rescue.project_col.splits",
        "dlg.local_rescue.project_col.user_splits",
        "dlg.local_rescue.project_col.overrides",
        "dlg.local_rescue.project_col.dead_queue",
    ]
    REQUEST_COL_KEYS = [
        "dlg.local_rescue.request_col.id",
        "dlg.local_rescue.request_col.requester",
        "dlg.local_rescue.request_col.project_id",
        "dlg.local_rescue.request_col.project",
        "dlg.local_rescue.request_col.summary",
    ]

    REQUEST_SUMMARY_KEYS = {
        "project_master": "dlg.local_rescue.summary.project_master",
        "project_profile": "dlg.local_rescue.summary.project_profile",
        "split_row": "dlg.local_rescue.summary.split_row",
        "cost_code_override": "dlg.local_rescue.summary.cost_code_override",
        "project_cost_override": "dlg.local_rescue.summary.project_cost_override",
    }

    def __init__(
        self,
        db,
        *,
        current_user: str = "local",
        is_admin: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._db = db
        self._current_user = current_user or "local"
        self._is_admin = bool(is_admin)
        self._service = LocalRescueService(db)
        self._projects: list[dict] = []
        self._requests: list[dict] = []
        self.setMinimumSize(980, 560)
        self._build_ui()
        self._apply_texts()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        self._hint = QLabel(self)
        self._hint.setWordWrap(True)
        outer.addWidget(self._hint)

        self._tabs = QTabWidget(self)
        self._tabs.addTab(self._build_submit_tab(), "")
        self._tabs.addTab(self._build_admin_tab(), "")
        outer.addWidget(self._tabs)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self._btn_close = QPushButton(self)
        self._btn_close.clicked.connect(self.accept)
        footer.addWidget(self._btn_close)
        outer.addLayout(footer)

    def _build_submit_tab(self) -> QWidget:
        box = QWidget(self)
        layout = QVBoxLayout(box)
        bar = QHBoxLayout()
        self.btn_scan = QPushButton(box)
        self.btn_scan.clicked.connect(self.refresh_projects)
        bar.addWidget(self.btn_scan)
        self.btn_submit = QPushButton(box)
        self.btn_submit.clicked.connect(self._submit_selected)
        bar.addWidget(self.btn_submit)
        bar.addStretch(1)
        layout.addLayout(bar)
        self.tbl_projects = QTableWidget(0, len(self.PROJECT_COL_KEYS), box)
        self.tbl_projects.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_projects.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_projects.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.tbl_projects.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.tbl_projects)
        return box

    def _build_admin_tab(self) -> QWidget:
        box = QWidget(self)
        layout = QVBoxLayout(box)
        bar = QHBoxLayout()
        self.btn_refresh_requests = QPushButton(box)
        self.btn_refresh_requests.clicked.connect(self.refresh_requests)
        bar.addWidget(self.btn_refresh_requests)
        self.btn_approve = QPushButton(box)
        self.btn_approve.clicked.connect(self._approve_selected)
        bar.addWidget(self.btn_approve)
        self.btn_reject = QPushButton(box)
        self.btn_reject.clicked.connect(self._reject_selected)
        bar.addWidget(self.btn_reject)
        bar.addStretch(1)
        layout.addLayout(bar)
        self.tbl_requests = QTableWidget(0, len(self.REQUEST_COL_KEYS), box)
        self.tbl_requests.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_requests.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_requests.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.tbl_requests.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.tbl_requests)
        self.lbl_admin = QLabel("", box)
        layout.addWidget(self.lbl_admin)
        return box

    def _apply_texts(self) -> None:
        self.setWindowTitle(t("dlg.local_rescue.title"))
        self._hint.setText(t("dlg.local_rescue.intro"))
        self._tabs.setTabText(0, t("dlg.local_rescue.tab.submit"))
        self._tabs.setTabText(1, t("dlg.local_rescue.tab.review"))
        self._btn_close.setText(t("common.close"))
        self.btn_scan.setText(t("dlg.local_rescue.scan"))
        self.btn_submit.setText(t("dlg.local_rescue.submit"))
        self.btn_refresh_requests.setText(t("dlg.local_rescue.refresh_requests"))
        self.btn_approve.setText(t("dlg.local_rescue.approve"))
        self.btn_reject.setText(t("dlg.local_rescue.reject"))
        self.tbl_projects.setHorizontalHeaderLabels([t(key) for key in self.PROJECT_COL_KEYS])
        self.tbl_requests.setHorizontalHeaderLabels([t(key) for key in self.REQUEST_COL_KEYS])

    def refresh(self) -> None:
        self._apply_texts()
        self.refresh_projects()
        self.refresh_requests()

    def refresh_projects(self) -> None:
        self._projects = self._service.scan_projects()
        self.tbl_projects.setRowCount(len(self._projects))
        for i, row in enumerate(self._projects):
            values = [
                row.get("project_id", ""),
                row.get("project_name", ""),
                row.get("profile_rows", 0),
                row.get("split_rows", 0),
                row.get("user_split_rows", 0),
                row.get("override_rows", 0),
                row.get("dead_queue_rows", 0),
            ]
            for j, value in enumerate(values):
                self.tbl_projects.setItem(i, j, QTableWidgetItem(str(value)))
        self.tbl_projects.resizeColumnsToContents()

    def refresh_requests(self) -> None:
        self._requests = self._service.pending_requests()
        self.tbl_requests.setRowCount(len(self._requests))
        for i, row in enumerate(self._requests):
            summary = row.get("summary") or {}
            counts = summary.get("counts") if isinstance(summary, dict) else {}
            values = [
                row.get("id", ""),
                row.get("requester_label") or row.get("requester_user_id") or "",
                row.get("project_id", ""),
                row.get("project_name", ""),
                ", ".join(
                    f"{t(self.REQUEST_SUMMARY_KEYS.get(k, ''), k)}:{v}"
                    for k, v in sorted((counts or {}).items())
                ),
            ]
            for j, value in enumerate(values):
                self.tbl_requests.setItem(i, j, QTableWidgetItem(str(value)))
        self.tbl_requests.resizeColumnsToContents()
        self.btn_approve.setEnabled(self._is_admin and bool(self._requests))
        self.btn_reject.setEnabled(self._is_admin and bool(self._requests))
        self.lbl_admin.setText("" if self._is_admin else t("dlg.local_rescue.not_admin"))

    def _selected_project_ids(self) -> list[str]:
        rows = {idx.row() for idx in self.tbl_projects.selectionModel().selectedRows()}
        return [
            str(self._projects[i].get("project_id") or "")
            for i in sorted(rows)
            if 0 <= i < len(self._projects)
        ]

    def _selected_request_ids(self) -> list[str]:
        rows = {idx.row() for idx in self.tbl_requests.selectionModel().selectedRows()}
        return [
            str(self._requests[i].get("id") or "")
            for i in sorted(rows)
            if 0 <= i < len(self._requests)
        ]

    def _submit_selected(self) -> None:
        project_ids = [pid for pid in self._selected_project_ids() if pid]
        if not project_ids:
            QMessageBox.information(
                self,
                t("dlg.local_rescue.title"),
                t("dlg.local_rescue.select_project"),
            )
            return
        created = []
        for pid in project_ids:
            created.append(
                self._service.create_project_request(
                    pid,
                    requester_user_id=self._current_user,
                    requester_label=self._current_user,
                )
            )
        self.refresh_requests()
        QMessageBox.information(
            self,
            t("dlg.local_rescue.title"),
            t("dlg.local_rescue.submit_done").format(n=len(created)),
        )

    def _approve_selected(self) -> None:
        if not self._is_admin:
            QMessageBox.warning(
                self,
                t("dlg.local_rescue.title"),
                t("dlg.local_rescue.admin_only"),
            )
            return
        request_ids = self._selected_request_ids()
        if not request_ids:
            QMessageBox.information(
                self,
                t("dlg.local_rescue.title"),
                t("dlg.local_rescue.select_approve"),
            )
            return
        if (
            QMessageBox.question(
                self,
                t("dlg.local_rescue.approve_title"),
                t("dlg.local_rescue.approve_confirm").format(n=len(request_ids)),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        total = 0
        for rid in request_ids:
            counts = self._service.approve_request(rid, approved_by=self._current_user)
            total += sum(int(v) for v in counts.values())
        self.refresh_requests()
        QMessageBox.information(
            self,
            t("dlg.local_rescue.title"),
            t("dlg.local_rescue.approve_done").format(total=total),
        )

    def _reject_selected(self) -> None:
        if not self._is_admin:
            QMessageBox.warning(
                self,
                t("dlg.local_rescue.title"),
                t("dlg.local_rescue.admin_only"),
            )
            return
        request_ids = self._selected_request_ids()
        if not request_ids:
            QMessageBox.information(
                self,
                t("dlg.local_rescue.title"),
                t("dlg.local_rescue.select_reject"),
            )
            return
        for rid in request_ids:
            self._service.reject_request(rid, rejected_by=self._current_user)
        self.refresh_requests()
        QMessageBox.information(
            self,
            t("dlg.local_rescue.title"),
            t("dlg.local_rescue.reject_done").format(n=len(request_ids)),
        )


__all__ = ["LocalRescueDialog"]
