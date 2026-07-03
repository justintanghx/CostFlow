"""Local data rescue dialog."""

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

from ..services.local_rescue_service import LocalRescueService


class LocalRescueDialog(QDialog):
    """Submit or approve project-scoped local rescue requests."""

    PROJECT_COLS = [
        "Project ID",
        "Project",
        "Profile",
        "Splits",
        "User splits",
        "Overrides",
        "Dead queue",
    ]
    REQUEST_COLS = ["Request ID", "Requester", "Project ID", "Project", "Summary"]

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
        self.setWindowTitle("本地数据救援")
        self.setMinimumSize(980, 560)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        hint = QLabel(
            "提交救援申请不会直接覆盖云端。管理员批准后，申请内的项目数据才会进入标准同步队列。",
            self,
        )
        hint.setWordWrap(True)
        outer.addWidget(hint)

        tabs = QTabWidget(self)
        tabs.addTab(self._build_submit_tab(), "提交申请")
        tabs.addTab(self._build_admin_tab(), "审批申请")
        outer.addWidget(tabs)

        footer = QHBoxLayout()
        footer.addStretch(1)
        btn_close = QPushButton("关闭", self)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        outer.addLayout(footer)

    def _build_submit_tab(self) -> QWidget:
        box = QWidget(self)
        layout = QVBoxLayout(box)
        bar = QHBoxLayout()
        btn_refresh = QPushButton("扫描本机", box)
        btn_refresh.clicked.connect(self.refresh_projects)
        bar.addWidget(btn_refresh)
        btn_submit = QPushButton("提交选中项目", box)
        btn_submit.clicked.connect(self._submit_selected)
        bar.addWidget(btn_submit)
        bar.addStretch(1)
        layout.addLayout(bar)
        self.tbl_projects = QTableWidget(0, len(self.PROJECT_COLS), box)
        self.tbl_projects.setHorizontalHeaderLabels(self.PROJECT_COLS)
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
        btn_refresh = QPushButton("刷新申请", box)
        btn_refresh.clicked.connect(self.refresh_requests)
        bar.addWidget(btn_refresh)
        self.btn_approve = QPushButton("批准选中申请", box)
        self.btn_approve.clicked.connect(self._approve_selected)
        bar.addWidget(self.btn_approve)
        self.btn_reject = QPushButton("拒绝选中申请", box)
        self.btn_reject.clicked.connect(self._reject_selected)
        bar.addWidget(self.btn_reject)
        bar.addStretch(1)
        layout.addLayout(bar)
        self.tbl_requests = QTableWidget(0, len(self.REQUEST_COLS), box)
        self.tbl_requests.setHorizontalHeaderLabels(self.REQUEST_COLS)
        self.tbl_requests.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_requests.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_requests.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.tbl_requests.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.tbl_requests)
        self.lbl_admin = QLabel("", box)
        layout.addWidget(self.lbl_admin)
        return box

    def refresh(self) -> None:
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
                ", ".join(f"{k}:{v}" for k, v in sorted((counts or {}).items())),
            ]
            for j, value in enumerate(values):
                self.tbl_requests.setItem(i, j, QTableWidgetItem(str(value)))
        self.tbl_requests.resizeColumnsToContents()
        self.btn_approve.setEnabled(self._is_admin and bool(self._requests))
        self.btn_reject.setEnabled(self._is_admin and bool(self._requests))
        self.lbl_admin.setText("" if self._is_admin else "当前账号不是管理员，只能提交申请。")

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
            QMessageBox.information(self, "本地数据救援", "请先选择要提交的项目。")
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
        QMessageBox.information(self, "本地数据救援", f"已提交 {len(created)} 个救援申请。")

    def _approve_selected(self) -> None:
        if not self._is_admin:
            QMessageBox.warning(self, "本地数据救援", "当前账号不是管理员。")
            return
        request_ids = self._selected_request_ids()
        if not request_ids:
            QMessageBox.information(self, "本地数据救援", "请先选择要批准的申请。")
            return
        if (
            QMessageBox.question(
                self,
                "批准救援申请",
                f"确认批准 {len(request_ids)} 个申请并把项目数据加入同步队列？",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        total = 0
        for rid in request_ids:
            counts = self._service.approve_request(rid, approved_by=self._current_user)
            total += sum(int(v) for v in counts.values())
        self.refresh_requests()
        QMessageBox.information(self, "本地数据救援", f"已批准，入队 {total} 行业务数据。")

    def _reject_selected(self) -> None:
        if not self._is_admin:
            QMessageBox.warning(self, "本地数据救援", "当前账号不是管理员。")
            return
        request_ids = self._selected_request_ids()
        if not request_ids:
            QMessageBox.information(self, "本地数据救援", "请先选择要拒绝的申请。")
            return
        for rid in request_ids:
            self._service.reject_request(rid, rejected_by=self._current_user)
        self.refresh_requests()
        QMessageBox.information(self, "本地数据救援", f"已拒绝 {len(request_ids)} 个申请。")


__all__ = ["LocalRescueDialog"]
