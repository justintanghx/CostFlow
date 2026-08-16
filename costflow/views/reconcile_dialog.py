from __future__ import annotations

import re
import time

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QGuiApplication
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)

from ..services.i18n import t
from ..services.reconcile import (
    content_reconcile,
    reconcile,
    summarize,
    summarize_content,
)

_TABLE_LABELS = {
    "cloud_project_profile": "项目信息",
    "cloud_project_cost_overrides": "项目成本覆盖",
    "cloud_project_mapping": "项目映射",
    "cloud_project_master": "项目主数据",
    "cloud_vendor_master": "供应商主数据",
    "cloud_vendor_mapping": "供应商映射",
    "cloud_cost_code_dict": "科目释义",
    "cloud_custom_cell_values": "自定义列",
    "cloud_contract_ledger": "合同台账",
    "cloud_contract_ledger_lines": "合同明细",
    "cloud_worker_master": "工人名单",
    "cloud_permission_rules": "权限规则",
    "split_rows": "拆分行（仅手动）",
    "cell_state": "单元格修改",
}

_PUSH_PROGRESS_RE = re.compile(
    r"^同步上行: 推 (?P<pushed>\d+) / 删 (?P<deleted>\d+) / "
    r"单元格 (?P<cells>\d+)\(失败 (?P<failed>\d+)\)。$"
)
_PULL_PROGRESS_RE = re.compile(
    r"^同步下行: 应用 (?P<applied>\d+) / 冲突 (?P<conflicts>\d+) / "
    r"单元格 (?P<cells>\d+)。$"
)


def _table_label(table: str) -> str:
    mapped = _TABLE_LABELS.get(table)
    if mapped:
        return t(f"dlg.table.{table}", mapped)
    return table


def _localized_progress(message: str) -> str:
    """Render the finite SyncEngine progress contract without leaking raw UI text."""

    clean = str(message or "").strip()
    exact = {
        "拉取云端数据 …": "dlg.reconcile.progress.pull_cloud",
        "核对本地独有数据 …": "dlg.reconcile.progress.check_local_only",
        "上传本地缺失数据 …": "dlg.reconcile.progress.upload_missing",
        "收口云端过期手改拆分行 …": "dlg.reconcile.progress.close_demoted",
    }
    if clean in exact:
        return t(exact[clean])
    if clean.startswith("核对 ") and clean.endswith(" …"):
        return t("dlg.reconcile.progress.check_table").format(table=clean[3:-2].strip())
    match = _PUSH_PROGRESS_RE.fullmatch(clean)
    if match:
        return t("dlg.reconcile.progress.push_summary").format(**match.groupdict())
    match = _PULL_PROGRESS_RE.fullmatch(clean)
    if match:
        return t("dlg.reconcile.progress.pull_summary").format(**match.groupdict())
    return t("dlg.reconcile.progress.working")


class _ProgressThrottle:
    def __init__(self, set_text, pump, *, interval: float = 0.3, clock=None):
        self._set_text = set_text
        self._pump = pump
        self._interval = interval
        self._clock = clock or time.monotonic
        self._last = 0.0

    def __call__(self, msg: str) -> None:
        self._set_text(msg)
        now = self._clock()
        if now - self._last >= self._interval:
            self._last = now
            self._pump()


class ReconcileDialog(QDialog):
    def __init__(self, cloud, db, parent=None):
        super().__init__(parent)
        self._cloud = cloud
        self._db = db
        self.setMinimumSize(560, 460)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        self._hint = QLabel(self)
        self._hint.setStyleSheet("color:#5f6368;")
        self._hint.setWordWrap(True)
        outer.addWidget(self._hint)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.btn_converge = QPushButton(self)
        self.btn_converge.clicked.connect(self.converge)
        bar.addWidget(self.btn_converge)
        self.btn_deep_check = QPushButton(self)
        self.btn_deep_check.clicked.connect(self.deep_check)
        bar.addWidget(self.btn_deep_check)
        self.btn_refresh = QPushButton(self)
        self.btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(self.btn_refresh)
        outer.addLayout(bar)

        self.table = QTableWidget(0, 5, self)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        outer.addWidget(self.table)

        self.lbl_status = QLabel("", self)
        outer.addWidget(self.lbl_status)

        self._apply_texts()

    def _apply_texts(self) -> None:
        self.setWindowTitle(t("dlg.reconcile.title"))
        self._hint.setText(t("dlg.reconcile.intro"))
        self.btn_converge.setText(t("dlg.reconcile.converge"))
        self.btn_converge.setToolTip(t("dlg.reconcile.converge_tooltip"))
        self.btn_deep_check.setText(t("dlg.reconcile.deep_check"))
        self.btn_deep_check.setToolTip(t("dlg.reconcile.deep_check_tooltip"))
        self.btn_refresh.setText(t("dlg.reconcile.refresh"))
        self.table.setHorizontalHeaderLabels(
            [
                t("dlg.reconcile.col_table"),
                t("dlg.reconcile.col_local"),
                t("dlg.reconcile.col_remote"),
                t("dlg.reconcile.col_diff"),
                t("dlg.reconcile.col_status"),
            ]
        )

    def refresh(self) -> None:
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            results = reconcile(self._cloud, self._db)
        except Exception as exc:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(
                self,
                t("dlg.reconcile.title"),
                _ui_error_message('dlg.reconcile.refresh_failed', exc, context='reconcile_dialog.refresh'),
            )
            return
        QGuiApplication.restoreOverrideCursor()

        self.table.setRowCount(len(results))
        for row_index, result in enumerate(results):
            row_label = _table_label(result.table)
            if result.error:
                cells = [
                    row_label,
                    str(result.local),
                    "-",
                    "-",
                    t("dlg.reconcile.status_error").format(error=result.error),
                ]
            elif result.match:
                cells = [
                    row_label,
                    str(result.local),
                    str(result.remote),
                    "0",
                    t("dlg.reconcile.status_match"),
                ]
            else:
                cells = [
                    row_label,
                    str(result.local),
                    str(result.remote),
                    f"{result.diff:+d}",
                    t("dlg.reconcile.status_mismatch"),
                ]
            for col_index, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if not result.match:
                    item.setForeground(QColor("#c5221f"))
                self.table.setItem(row_index, col_index, item)

        ok, bad = summarize(results)
        if bad == 0:
            self.lbl_status.setText(t("dlg.reconcile.summary_ok").format(ok=ok))
            self.lbl_status.setStyleSheet("color:#188038;")
            return
        self.lbl_status.setText(t("dlg.reconcile.summary_bad").format(bad=bad, ok=ok))
        self.lbl_status.setStyleSheet("color:#c5221f;")

    def deep_check(self) -> None:
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            results = content_reconcile(self._cloud, self._db)
        except Exception as exc:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(
                self,
                t("dlg.reconcile.deep_title"),
                _ui_error_message('dlg.reconcile.deep_failed', exc, context='reconcile_dialog.deep_check'),
            )
            return
        QGuiApplication.restoreOverrideCursor()

        ok, bad = summarize_content(results)
        if bad == 0:
            QMessageBox.information(
                self,
                t("dlg.reconcile.deep_title"),
                t("dlg.reconcile.deep_ok").format(ok=ok),
            )
            return

        def _sample(keys: list[str]) -> str:
            shown = ", ".join(keys[:5])
            if len(keys) > 5:
                shown += t("dlg.reconcile.deep_more").format(total=len(keys))
            return shown

        lines: list[str] = []
        for result in results:
            if result.match:
                continue
            row_label = _table_label(result.table)
            if result.error:
                lines.append(
                    t("dlg.reconcile.deep_line_error").format(
                        table=row_label,
                        error=result.error,
                    )
                )
                continue
            parts: list[str] = []
            if result.rev_mismatch:
                parts.append(
                    t("dlg.reconcile.deep_rev_mismatch").format(
                        count=len(result.rev_mismatch),
                        sample=_sample(result.rev_mismatch),
                    )
                )
            if result.local_only:
                parts.append(
                    t("dlg.reconcile.deep_local_only").format(
                        count=len(result.local_only),
                        sample=_sample(result.local_only),
                    )
                )
            if result.remote_only:
                parts.append(
                    t("dlg.reconcile.deep_remote_only").format(
                        count=len(result.remote_only),
                        sample=_sample(result.remote_only),
                    )
                )
            lines.append(
                t("dlg.reconcile.deep_line").format(
                    table=row_label,
                    parts="; ".join(parts),
                )
            )
        QMessageBox.warning(
            self,
            t("dlg.reconcile.deep_title"),
            t("dlg.reconcile.deep_result_header").format(bad=bad, ok=ok)
            + "\n\n"
            + "\n".join(lines)
            + "\n\n"
            + t("dlg.reconcile.deep_result_footer"),
        )

    def converge(self) -> None:
        confirm = QMessageBox.question(
            self,
            t("dlg.reconcile.converge"),
            t("dlg.reconcile.converge_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            from costflow.services.sync_engine import SyncEngine

            progress = _ProgressThrottle(
                lambda message: self.lbl_status.setText(_localized_progress(message)),
                QGuiApplication.processEvents,
            )
            res = SyncEngine(self._cloud, self._db).reconcile_and_converge(progress=progress)
        except Exception as exc:
            QGuiApplication.restoreOverrideCursor()
            QMessageBox.warning(
                self,
                t("dlg.reconcile.converge"),
                _ui_error_message('dlg.reconcile.converge_failed', exc, context='reconcile_dialog.converge'),
            )
            return
        QGuiApplication.restoreOverrideCursor()

        if res.get("status") == "offline":
            QMessageBox.information(
                self,
                t("dlg.reconcile.converge"),
                t("dlg.reconcile.converge_offline"),
            )
            return

        up = int((res.get("push") or {}).get("pushed", 0))
        down = int((res.get("pulled_first") or {}).get("applied", 0))
        QMessageBox.information(
            self,
            t("dlg.reconcile.converge"),
            t("dlg.reconcile.converge_done").format(up=up, down=down),
        )
        self.refresh()


__all__ = ["ReconcileDialog"]
